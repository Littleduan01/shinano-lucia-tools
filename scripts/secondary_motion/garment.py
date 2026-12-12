"""Map the fitted costume geometry back to FBX IDs through the GLB triangle slices."""

import json
import struct

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from shinano_motion import bone_hash

from .drawable import Geometry
from .fabric import LODS, Lod, decode, encode, project, require, u32


def costume(glb):
    length = u32(glb, 12)
    doc = json.loads(glb[20 : 20 + length])

    def read(i, width):
        acc = doc["accessors"][i]
        view = doc["bufferViews"][acc["bufferView"]]
        dtype = {5123: "<u2", 5125: "<u4", 5126: "<f4"}[acc["componentType"]]
        return np.frombuffer(
            glb,
            dtype,
            acc["count"] * width,
            28 + length + view.get("byteOffset", 0) + acc.get("byteOffset", 0),
        ).reshape(-1, width)

    (prim,) = next(m for m in doc["meshes"] if m["name"] == "shinano_Shinano_costume")["primitives"]
    coords = read(prim["attributes"]["POSITION"], 3)[:, [0, 2, 1]] * [1, -1, 1]
    triangles = read(prim["indices"], 1).reshape(-1, 3)
    require(len(triangles) == 68570, "unexpected costume")
    return coords, triangles


class Outfit:
    def __init__(self, assets):
        path = assets / "garment.json"
        report = json.loads((assets / "shinano_adapt_report.json").read_text())
        self.g, self.tri = costume((assets / "shinano_rigged.glb").read_bytes())
        self.straps = np.full(len(self.g), -1, int)
        self.belt_weight = np.zeros(len(self.g))
        self.layers = np.zeros(len(self.g), int)
        self.influence = np.zeros(len(self.g))
        for name, (v, e) in json.loads(path.read_text(encoding="utf-8")).items():
            src = np.asarray([x[0] for x in v]) * report["scale"] + report["offset"]
            dist, match = cKDTree(src).query(self.g)
            good = dist < 1e-5
            if name == "Cloth_sweater":
                graph = coo_matrix((np.ones(len(e)), np.transpose(e)), shape=(len(v), len(v)))
                group = connected_components(graph, directed=False)[1]
                ids = [i for i, (_, w) in enumerate(v) if any(k.startswith("BeltB") for k in w)]
                (label,) = set(group[ids])
                chosen = (group[match] == label) & good
                self.straps[chosen] = match[chosen]
                weight = np.array(
                    [sum(w for key, w in rec.items() if key.startswith("BeltB")) for _, rec in v]
                )
                self.belt_weight[chosen] = weight[match[chosen]]
                require(len(set(match[chosen])) == 750, "belt correspondence failed")
            w = np.array([sum(w for key, w in rec.items() if key.startswith("Skirt_")) for _, rec in v])
            if not np.all(cKDTree(self.g).query(src[w > 0])[0] < 1e-5):
                raise ValueError("weighted garment vertex missing")
            pick = good & (w[match] > 0)
            require(not np.any(self.layers[pick]), "ambiguous garment correspondence")
            self.layers[pick] = {"Cloth_skirt": 1, "Cloth_dress": 2, "Cloth_sweater": 3}[name]
            self.influence[pick] = w[match[pick]]
        require(not np.any((self.straps >= 0) & (self.layers != 0)), "overlapping parts")

    def extract(self, data, virt, part):
        corners, indices, tri, removed = [], [], [], {}
        streams = {k: [] for k in (4, 11, 16, 17, 20, 21, 24, 25, 26, 28, 29)}
        for i in (2, 3, 4):
            g = Geometry(data, virt, i)
            sl = self.tri[(i - 2) * 24000 : (i - 1) * 24000]
            ids = np.array(list(dict.fromkeys(sl.ravel())))
            require(
                len(ids) == g.n and np.array_equal(ids[g.tri[g.live]], sl[g.live]),
                "GLB and active meshlets have different order",
            )
            pos = g.positions()
            if part == "straps":
                n = (self.straps[sl] >= 0).sum(1)
                require(not np.any((n > 0) & (n < 3)), "strap boundary split")
                selection = n == 3
            elif part == "hem":
                moving = (self.layers[ids] != 0) & (self.influence[ids] > 0.08) & (pos[:, 2] < 0.032)
                selection = moving[g.tri].any(1)
            else:
                raise ValueError(part)
            selection &= g.live
            if not selection.any():
                continue
            ix, remapped = np.unique(g.tri[selection].ravel(), return_inverse=True)
            tri.append(remapped.reshape(-1, 3) + sum(map(len, indices)))
            corners.append(pos[ix])
            indices.append(ids[ix])
            for k, buffer in streams.items():
                buffer.append(g.stream(k)[ix].copy())
            g.remove(selection)
            removed[i] = int(selection.sum())
        ids = np.concatenate(indices)
        xyz = np.vstack(corners)
        # Use the same fitted position for every UV or meshlet duplicate.
        # Stable GLB rest positions also identify the splits across two draws.
        keys = (
            self.straps[ids]
            if part == "straps"
            else np.unique(self.g[ids], axis=0, return_inverse=True)[1].ravel()
        )
        _, first, inverse = np.unique(keys, return_index=True, return_inverse=True)
        welded = xyz[first[inverse.ravel()]]
        require(np.max(np.abs(welded - xyz)) < 0.000055, "seam disagreement")
        return welded, np.vstack(tri), {k: np.vstack(v) for k, v in streams.items()}, removed, ids


def back_fit(x):
    # Offset past the shoulder seam, not at the seam. The coat flares most
    # near the waist; letting the strap fall behind it prevents side clipping.
    t = np.clip((0.346 - x[:, 2]) / 0.32, 0, 1)
    x[:, 1] += 0.055 * t * t * (3 - 2 * t)


def strap_grid(side):
    # Four stations, end first. The two garment islands have transposed topology.
    rows = (
        np.array(
            [
                [[232, 381, -607], [253, 436, -589]],
                [[327, 270, -151], [300, 314, -121]],
                [[282, 129, 263], [258, 156, 293]],
                [[242, 71, 362], [210, 84, 404]],
            ],
            float,
        )
        / 1000
    )
    rows[:, :, 0] *= side
    back_fit(rows.reshape(-1, 3))
    if side > 0:
        return rows.transpose(1, 0, 2).reshape(-1, 3)
    return rows[:, ::-1, :].reshape(-1, 3)


def add_arm_joints(lod):
    left, right = map(bone_hash, ("SKEL_L_UpperArm", "SKEL_R_UpperArm"))
    # The primary table's odd bucket is full. Reuse the old clavicle key
    # referenced only by the two strips being refitted. No other IDs move.
    b = lod.data
    old = bone_hash("BM_R_Clavicle")
    table = lod.tables[0][:, :32].view("<u4")
    ids = np.r_[28:36, 64:72]
    outside = np.ones(lod.n, bool)
    outside[ids] = False
    require(old not in table[outside], "clavicle used outside straps")
    key = lod.base + 0x190
    from .fabric import sys_ptr

    groups = u32(b, key + 24)
    require((old >> 7) % groups == (right >> 7) % groups, "invalid hash replacement")
    at = sys_ptr(b, key + 32) + ((old >> 7) % groups) * 144
    (slot,) = [i for i in range(16) if u32(b, at + 16 + 8 * i) == old]
    b[at + slot] = right & 127
    struct.pack_into("<I", b, at + 16 + slot * 8, right)
    table[table == old] = right
    lod.register(left, np.arange(28, 36))
    lod.register(right, np.arange(64, 72))
    return left, right


def straps(data, virt, cloth, outfit):
    pos, tri, streams, removed, ids = outfit.extract(data, virt, "straps")
    require(removed == {3: 756, 4: 740} and len(pos) == 1830, "strap geometry changed")
    for base in LODS:
        lod = Lod(cloth, base)
        left, right = add_arm_joints(lod)
        left_faces = lod.fit(np.arange(28, 36), strap_grid(1), [left] * 3, [255, 230, 175, 0] * 2)
        right_faces = lod.fit(
            np.arange(64, 72), strap_grid(-1), [right] * 3, np.repeat([255, 230, 175, 0], 2)
        )
        for table, joint in zip(lod.tables, ("BM_Spine5", "BM_Spine5", "BM_Spine4")):
            for rows, arm in [
                (np.arange(28, 36), np.tile([18, 39, 104, 255], 2)),
                (np.arange(64, 72), np.repeat([18, 39, 104, 255], 2)),
            ]:
                table[:, :32].view("<u4")[rows, 1] = bone_hash(joint)
                table[rows, 32] = arm
                table[rows, 33] = 255 - arm
        lod.check_maps()
    # FBX influence at the two sloping stitch lines is .15-.17 on the fixed
    # shoulder trim, .24-.27 on the first moving loop below it. Never use Z
    # alone: the trim overlaps both straps over a 100 mm height range.
    active = outfit.belt_weight[ids] > 0.175
    info = {"vertices": len(pos), "triangles": len(tri), "removed": removed, "bound": int(active.sum())}
    # Keep the stitch line on the arm. Offload the free length onto the
    # torso progressively instead of swinging the entire meter with the elbow.
    p = pos[active].copy()
    back_fit(p)
    pos[active] = p
    arm = np.rint(np.interp(p[:, 2], [-0.60, -0.136, 0.278, 0.36, 0.395], [18, 39, 104, 220, 255])).astype(
        int
    )
    streams[20][active, 1] = 64
    streams[16][active, 0] = arm
    streams[16][active, 1] = 255 - arm
    info["release"] = True
    first = streams[20].astype("<u4")
    for sign, faces, key in [(1, left_faces, "L"), (-1, right_faces, "R")]:
        sel = (sign * pos[:, 0] > 0) & active
        p = pos[sel]
        grid = lod.points[:, :3].astype(float)
        idx, weight = project(p, grid, faces)
        initial = (grid[idx] * weight[:, :, None]).sum(1) / 255
        mm = np.linalg.norm(initial - p, axis=1) * 1000
        require(
            np.max(mm) < 30 and np.all(first[sel, 0] == (10 if sign > 0 else 1)),
            "strap assignment outside shoulder or strip",
        )
        require(np.min(np.sum(lod.free[idx] * weight, axis=1)) > 0, "inactive shoulder link")
        info[key] = {
            "bound": len(p),
            "above_old_cut": int((p[:, 2] >= 0.285).sum()),
            "distances_mm": np.round(np.percentile(mm, [50, 95, 100]), 3).tolist(),
        }
        first[sel] = encode(first[sel], idx, weight, np.ones(len(p), bool))
    require(active.sum() == info["L"]["bound"] + info["R"]["bound"], "unassigned strap")
    streams[20] = first
    streams[21] = streams[21].astype("<u4")
    decode(first)
    return pos, tri, streams, removed, active, info
