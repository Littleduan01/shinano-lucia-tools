"""Validate the entire assembled drawable and both cloth levels before packaging."""

import numpy as np
from shinano_motion import bone_hash

from .drawable import Geometry
from .fabric import LODS, Lod, decode, require
from .layers import MotionParts


def validate(model, virt, body, old, old_cloth, report):
    g = MotionParts(model, virt)
    links, weight, enabled = decode(g.stream(20, "<u4"))
    expected = {"ribbon": (0, 509, 0, 12)}
    expected["tail"] = (509, 1036, 46, 56)
    expected.update(right_ribbon=(1036, 1538, 36, 46), ear_L=(1538, 2538, 12, 20), ear_R=(2538, 3538, 20, 28))
    require(
        (g.stream(20, "<u4")[1538:3538, 0] & 4095 == 11).all() and (g.stream(16)[1538:3538, 0] == 255).all(),
        "head weights changed",
    )
    expected["straps"] = (3538, 5368, 28, 72)
    active = enabled[3538:5368]
    strap_pos = g.positions()[3538:5368]
    side = strap_pos[:, 0]
    for sign, key, low in [(1, "L", 28), (-1, "R", 64)]:
        select = active & (side * sign > 0)
        group = links[3538:5368][select]
        require(
            select.sum() == report["straps"][key]["bound"] and group.min() >= low and group.max() < low + 8,
            "crossed back straps",
        )
        require((select & (strap_pos[:, 2] >= 0.285)).sum() == 130, "first shoulder loops missing")
    from .skirt import COLS, FIRST, TOTAL

    expected["hem"] = (5368, 5368 + report["hem"]["vertices"], FIRST, TOTAL)
    require(sum(report["hem"]["layers"].values()) == int(enabled[5368:].sum()), "missing skirt layer")
    require([geo.n for geo in g.parts] == [5368, 2796, 1741, 2645], "layer buffers missing")
    for geo, name, tri_count in zip(
        g.parts[1:], ("skirt", "dress", "sweater"), (3996, 3112, 4045), strict=True
    ):
        require(len(geo.tri) == tri_count and geo.live.all(), "wrong layer triangle count")
        require(
            decode(geo.stream(20, "<u4"))[2].sum() == report["hem"]["layers"][name],
            "layer binding count mismatch",
        )
    require(g.n == max(span[1] for span in expected.values()), "unexpected draw size")
    active_ids = np.zeros(Lod(body, LODS[0]).n, bool)
    for name, (start, end, lo, hi) in expected.items():
        if name == "straps":
            active_ids[28:36] = active_ids[64:72] = True
        else:
            active_ids[lo:hi] = True
        used = enabled[start:end]
        ids = links[start:end][used]
        require(
            used.sum() == report[name]["bound"] and ids.min() >= lo and ids.max() < hi,
            "cross-wired components",
        )
        require(
            np.sum(np.all((g.tri >= start) & (g.tri < end), axis=1)) == report[name]["triangles"],
            "broken component boundary",
        )
    # All vertices split for normals or UVs must receive identical deformation.
    xyz = g.positions()
    _, index, inv = np.unique(xyz, axis=0, return_index=True, return_inverse=True)
    joint_data = g.stream(20, "<u4")
    require(
        np.array_equal(joint_data >> 12, joint_data[index[inv.ravel()]] >> 12),
        "split seam has different cloth links",
    )
    static = sum(int(Geometry(old, 12176, i).live.sum()) for i in range(8))
    live = sum(int(Geometry(model, virt, i).live.sum()) for i in range(7)) + int(g.live.sum())
    require(static == live, "triangle count changed")
    result = {"visible_triangle_count": live, "unique_motion_vertices": len(index)}
    for base in LODS:
        lod = Lod(body, base)
        initial = Lod(old_cloth, base)
        lod.check()
        lod.check_maps()
        head = bone_hash("SKEL_Head")
        lod.check_maps(head)
        for table in lod.tables:
            require(
                np.all(table[12:28, :32].view("<u4")[:, 0] == head) and np.all(table[12:28, 32] == 255),
                "ear anchors not attached to head",
            )
        for start, side in [(28, "L"), (64, "R")]:
            anchor = bone_hash("SKEL_" + side + "_UpperArm")
            lod.check_maps(anchor)
            for table in lod.tables:
                require(
                    np.all(table[start : start + 8, :32].view("<u4")[:, 0] == anchor), "wrong strap anchor"
                )
        intact = ~active_ids[: initial.n]
        require(np.array_equal(initial.points[intact], lod.points[: initial.n][intact]), "other cloth moved")
        require(np.array_equal(initial.quads, lod.quads[: len(initial.quads)]), "topology changed")
        require(np.array_equal(initial.free == 0, lod.free[: initial.n] == 0), "pin mask changed")
        require(lod.n == TOTAL and len(lod.quads) == 124, "missing hem")
        require(
            (lod.free[FIRST : FIRST + COLS] == 0).all() and (lod.free[FIRST + COLS :] > 0).all(),
            "waist pin mask",
        )
        for table in lod.tables:
            require((table[FIRST:, 32:].sum(1) == 255).all(), "bad joint blend")
        require(np.max(lod.adj[FIRST:, 6:10]) < TOTAL, "bad neighbor")
        for batch in lod.edges.reshape(-1, 8):
            use = batch[batch["a"] != batch["b"]]
            require(len(set(use["a"]) | set(use["b"])) == len(use) * 2, "edge batch conflict")
        from itertools import combinations

        allowed = {tuple(sorted(t)) for q in lod.quads[len(initial.quads) :] for t in combinations(q, 3)}
        require(
            all(tuple(sorted(t)) in allowed for t in links[5368:][enabled[5368:]]),
            "hem vertex not linked to adjacent particles",
        )
        if base == LODS[0]:
            high = lod
        else:
            require(np.array_equal(lod.points, high.points), "LOD pop in particle rests")
        require(np.all(active_ids[links[enabled]]), "reference escaped the fitted strips")

    # A deterministic transverse perturbation. This checks the encoded attachment
    # response only. It is not an approximation of the game's Verlet solver.
    for label, (a, b, low, high) in expected.items():
        test = np.zeros(lod.n)
        which = np.r_[28:36, 64:72] if label == "straps" else np.arange(low, high)
        test[which] = 0.05 * lod.free[which].astype(float) / 255
        dx = np.where(enabled, (test[links] * weight).sum(1) / 255, 0)
        require(np.count_nonzero(dx[:a]) == 0 and np.count_nonzero(dx[b:]) == 0, "leaked motion")
        limit = 0.034 if label.startswith("ear_") else 0.043 if label == "hem" else 0.045
        require(np.all(dx[~enabled] == 0) and dx.max() > limit, "missing motion")
        result[label] = {
            "test_tip_mm": round(dx.max() * 1000, 2),
            "unbound_vertices": int((~enabled[a:b]).sum()),
            "moved_by_synthetic_input": int((dx > 0).sum()),
        }
    report["checks"] = result
