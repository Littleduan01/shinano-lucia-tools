"""Build the tested near-LOD physics from local game and model inputs."""

import hashlib
import json
from pathlib import Path

import numpy as np
from shinano_motion import bone_hash
from shinano_outfit_fit import smooth

from .drawable import SECMO, Geometry, bind, gather, wide_shader
from .fabric import (
    LODS,
    Lod,
    decode,
    ear_grid,
    require,
    ribbon_grid,
    right_grid,
    tail_grid,
    u32,
)
from .garment import Outfit, straps
from .layers import MotionParts, emit
from .skirt import hem

CLOTH = Path("packs.rpf/d36aafde6d1460da.rpf/972afd1c910f7ec4")
REF = Path("packs.rpf/d4f6047efdf04bb0.rpf/c77704339afd77ac.zdd")

VIRT = 12176


def fit_points(assets):
    adapted = json.loads((assets / "shinano_adapt_report.json").read_text(encoding="utf-8"))
    src = json.loads((assets / "accessories.json").read_text(encoding="utf-8"))

    def fit(key):
        points = np.asarray(src[key]) * adapted["scale"] + adapted["offset"]
        neck = smooth((points[:, 2] - 0.345) / 0.158) * smooth((0.23 - np.abs(points[:, 0])) / 0.09)
        points[:, 1] -= 0.039 * neck
        points[:, 2] -= 0.010 * neck
        return points

    return fit("positions"), fit("tail"), fit("right"), fit("ears")


def verify_model(before, model, virt, bundle):
    pos, triangles, streams, removed = bundle
    for i in range(7):
        old, new = Geometry(before, VIRT, i), Geometry(model, virt, i)
        require(old.material == new.material and old.n == new.n, "unrelated material or mesh changed")
        require(np.array_equal(old.positions(), new.positions()), "unrelated position changed")
        changed = old.words != new.words
        require(
            changed.sum() == removed.get(i, 0) and not new.live[changed].any(),
            "incorrect primitive suppression",
        )
        vb = u32(before, old.vb + 8) * 4
        require(before[old.base : old.base + vb] == model[new.base : new.base + vb], "modified static buffer")
    g = MotionParts(model, virt)
    require(
        all(v.material == 5 and u32(model, v.shader) == SECMO for v in g.parts),
        "wrong secondary motion effect",
    )
    require(np.array_equal(g.tri, triangles) and g.live.all(), "meshlet decode mismatch")
    step = g.step
    # Z has 16 bits across the entire draw, including the tail when present.
    require(
        np.all(np.abs(g.positions() - pos) <= step * 0.501 + 1e-7)
        and np.max(np.abs(g.positions() - pos)) < 0.000012,
        "rest shape exceeded quantization tolerance",
    )
    for j, s in streams.items():
        require(g.stream(j).tobytes() == s.tobytes(), f"payload mismatch on stream {j}")
    joints = np.hstack([g.stream(j, "<u4") & 4095 for j in (20, 21)])
    weights = np.hstack([g.stream(j) for j in (16, 17)])
    require(joints.max() < 67 and (weights.sum(1) == 255).all(), "skin corruption")
    _, _, active = decode(g.stream(20, "<u4"))
    return int(active.sum())


def build(src, virt, assets, body, reference):
    require(virt == VIRT, "unexpected near-LOD page layout")
    require(
        hashlib.sha256(body).hexdigest()
        == "34f980c527bed6f65728e47f8142c1f7c7f85eb809fce30bba41a1ced1166c79",
        "unsupported clothing physics resource",
    )
    ribbon, tail, right, ears = fit_points(assets)
    outfit = Outfit(assets)
    data, cloth = bytearray(src), bytearray(body)
    for base in LODS:
        lod = Lod(cloth, base)
        faces = lod.fit(
            np.arange(12),
            ribbon_grid(),
            [bone_hash("BM_Spine5")] * 2 + [bone_hash("BM_Spine4")],
            np.repeat([0, 48, 124, 200, 240, 255], 2),
        )
        tail_faces = lod.fit(
            np.arange(46, 56),
            tail_grid(),
            [bone_hash("BM_RearSpine1")] * 2 + [bone_hash("BM_Spine0")],
            np.repeat([255, 212, 123, 52, 0], 2),
        )
        head = bone_hash("SKEL_Head")
        lod.register(head, np.arange(12, 28))
        left_faces = lod.fit(np.arange(12, 20), ear_grid(1), [head] * 3, np.repeat([185, 102, 36, 0], 2))
        right_faces = lod.fit(np.arange(20, 28), ear_grid(-1), [head] * 3, np.repeat([185, 102, 36, 0], 2))
        bow_faces = lod.fit(
            np.arange(36, 46),
            right_grid(),
            [bone_hash("BM_Spine5")] * 2 + [bone_hash("BM_Spine4")],
            np.repeat([255, 228, 162, 74, 0], 2),
        )

    report, removed = {}, {}
    positions, triangles, parts = [], [], []

    def append(label, p, t, s, counts, moving, metrics):
        triangles.append(t + sum(map(len, positions)))
        positions.append(p)
        parts.append(s)
        report[label] = dict(metrics, vertices=len(p), triangles=len(t), bound=int(moving.sum()))
        for slot, number in counts.items():
            removed[slot] = removed.get(slot, 0) + number

    for label, points, slots, links, expected, limit in [
        ("ribbon", ribbon, (2, 3, 4), faces, 509, 6),
        ("tail", tail, (6,), tail_faces, 527, 45),
        ("right_ribbon", right, (2, 3, 4), bow_faces, 502, 6),
        ("ear_L", ears[ears[:, 0] > 0], (6,), left_faces, 1000, 35),
        ("ear_R", ears[ears[:, 0] < 0], (6,), right_faces, 1000, 35),
    ]:
        p, t, s, counts = gather(data, VIRT, slots, points)
        ear = label.startswith("ear_")
        if ear:
            moving = p[:, 2] > 0.751
        elif label == "tail":
            moving = p[:, 2] < -0.245
        else:
            pin = ribbon_grid()[:2] if label == "ribbon" else right_grid()[-2:]
            moving = np.linalg.norm(p - pin.mean(0), axis=1) > 0.006
        errors = bind(p, s, lod, links, moving, ear=ear)
        require(len(p) == expected and errors[-1] < limit, f"unexpected {label} surface")
        append(label, p, t, s, counts, moving, {"distances_mm": errors})
    del lod
    for label, attach in [("straps", straps), ("hem", hem)]:
        append(label, *attach(data, VIRT, cloth, outfit))
    pos, tri = np.vstack(positions), np.vstack(triangles)
    s = {k: np.vstack([v[k] for v in parts]) for k in parts[0]}
    system = data[:VIRT]
    shader = wide_shader(system, Geometry(data, VIRT, 7).sg, reference)
    emit(system, data, VIRT, shader, (pos, tri, s, removed), outfit.sizes)
    model = bytes(system + data[VIRT:])
    report["layer_draws"] = outfit.sizes
    report["active"] = verify_model(src, model, len(system), (pos, tri, s, removed))
    require(report["active"] == 9942, "unexpected number of bound vertices")
    from .validation import validate

    validate(model, len(system), cloth, src, body, report)
    return model, len(system), bytes(cloth), report
