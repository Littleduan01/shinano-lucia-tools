"""Extend the original pair of fabric LODs with an independent, closed skirt surface."""

import struct

import numpy as np
from scipy.spatial.transform import Rotation
from shinano_motion import bone_hash

from .drawable import SYS, align, put
from .fabric import LODS, Lod, encode, require, sys_ptr, u32

FIRST, ROWS, COLS = 72, 5, 24
COUNT = ROWS * COLS
TOTAL = FIRST + COUNT
Z = np.array([0.032, -0.031, -0.094, -0.157, -0.220])
RX = np.array([0.196, 0.226, 0.259, 0.286, 0.294])
RY = np.array([0.175, 0.198, 0.224, 0.250, 0.257])
Y = np.array([0.021, 0.030, 0.037, 0.045, 0.048])
FREE = np.array([0, 46, 105, 176, 227], dtype="u1")


def ring_geometry():
    angle = 2 * np.pi * np.arange(COLS) / COLS
    point = np.stack(
        (
            RX[:, None] * np.cos(angle),
            Y[:, None] + RY[:, None] * np.sin(angle),
            np.broadcast_to(Z[:, None], (ROWS, COLS)),
        ),
        axis=2,
    ).reshape(-1, 3)
    i = np.arange(COUNT).reshape(ROWS, COLS)
    right, left = np.roll(i, -1, axis=1), np.roll(i, 1, axis=1)
    up, down = np.vstack((i[0], i[:-1])), np.vstack((i[1:], i[-1]))
    faces = np.stack((i[:-1], i[1:], right[1:], right[:-1]), axis=-1).reshape(-1, 4)
    links = np.stack([right, left, up, down]).reshape(4, COUNT)

    def unit(v):
        return v / np.linalg.norm(v, axis=1)[:, None]

    # Same row-vector convention as the existing rest frames.
    tangent = unit(point[links[1]] - point[links[0]])
    normal = unit(np.cross(tangent, point[links[3]] - point[links[2]]))
    frame = Rotation.from_matrix(np.stack((tangent, np.cross(normal, tangent), normal), axis=1)).as_quat()
    quad = point[faces]
    area = np.zeros(COUNT)
    quarter = np.linalg.norm(np.cross(quad[:, 2] - quad[:, 0], quad[:, 3] - quad[:, 1]), axis=1) / 8
    np.add.at(area, faces, quarter[:, None])
    particle = np.column_stack((point, 2 / area)).astype("<f4")
    rest = np.column_stack((point, frame, particle[:, 3], area)).astype("<f4")
    adj = np.zeros((COUNT, 11), "<u2")
    adj[:, 0] = np.repeat(np.rint(FREE.astype(float) * 655 / 255), COLS)
    adj[:, 1] = 32767
    adj[:, 2] = np.rint(np.linalg.norm(point - point[np.arange(COUNT) % COLS], axis=1) * 4295)
    adj[:COLS, 2] = 65535
    adj[:, 3] = FIRST + np.arange(COUNT) % COLS
    adj[:, 4] = 52428
    adj[:, 5] = 0x404
    adj[:COLS, 5] = adj[-COLS:, 5] = 0x303
    adj[:, 6:10] = FIRST + links[[0, 2, 1, 3]].T
    adj[:COLS, 6:10] = np.column_stack([left[0] + FIRST, down[0] + FIRST, right[0] + FIRST, np.zeros(COLS)])
    adj[-COLS:, 9] = 0
    adj[:, 10] = 65535
    return particle, rest, faces, links, adj


def batches(point, dtype, detailed):
    rows = np.arange(COUNT).reshape(ROWS, COLS)
    stretch, shear, bend = [], [], []

    def add(out, x, y):
        out.extend(zip(x.ravel().tolist(), y.ravel().tolist()))

    for parity in (0, 1):
        a = rows[:, parity::2]
        add(stretch, a, np.roll(rows, -1, axis=1)[:, parity::2])
    add(stretch, rows[:-1], rows[1:])
    if detailed:
        for direction in (1, -1):
            add(shear, rows[:-1], np.roll(rows[1:], direction, axis=1))
        for parity in (0, 1):
            take = (np.arange(COLS) // 2) % 2 == parity
            add(bend, rows[:, take], np.roll(rows, -2, axis=1)[:, take])
        add(bend, rows[:-2], rows[2:])
    edges = np.array(stretch + shear + bend)
    require(
        all(len(set(block.ravel())) == 16 for block in edges.reshape(-1, 8, 2)),
        "ring edge batch shares particles",
    )
    require(len({tuple(sorted(pair)) for pair in edges}) == len(edges), "duplicate edge")
    raw = np.zeros(len(edges), dtype=dtype)
    raw["a"], raw["b"] = (edges + FIRST).T
    raw["length"] = np.linalg.norm(point[edges[:, 0]] - point[edges[:, 1]], axis=1)
    raw["flag"][: len(stretch)] = 0xFFFE0000
    raw["k"][len(stretch) : len(stretch) + len(shear)] = 55.0
    raw["k"][len(stretch) + len(shear) :] = 86.0
    return raw, np.array([len(stretch), len(shear), len(bend)])


def extend(body):
    # All original arrays stay at their offsets. Write expanded arrays in the
    # same virtual page, then update only their headers and accounting fields.
    source = bytearray(body)
    joints = [bone_hash(name) for name in ("SKEL_Pelvis", "SKEL_L_Thigh", "SKEL_R_Thigh")]
    for base in LODS:
        lod = Lod(source, base)
        for joint in joints:
            lod.register(joint, np.array([], dtype=int))
    out = bytearray(source)
    particle, rest, faces, links, adj = ring_geometry()
    skin = np.zeros((COUNT, 40), "u1")
    hashes = skin[:, :32].view("<u4")
    hashes[:] = joints[0]
    hashes[:, 1:3] = joints[1:]
    # Prefer the near leg at each side and blend at the front and rear seams.
    left = np.clip(0.5 + particle[:, 0] / 0.19, 0, 1)
    follow = np.repeat([0, 48, 102, 146, 176], COLS)
    skin[:, 32] = 255 - follow
    skin[:, 33] = np.rint(follow * left)
    skin[:, 34] = follow - skin[:, 33]

    def append(at, array):
        # The simulation reads eight floats at a time with aligned vector loads.
        out.extend(bytes(-len(out) % 32))
        put(out, at, "Q", SYS + len(out))
        out.extend(array.tobytes())

    for base in LODS:
        old = Lod(source, base)
        edges, added = batches(particle[:, :3], old.edges.dtype, base == LODS[0])
        edge = np.concatenate((edges, old.edges))
        append(base + 8, np.vstack((old.points, particle)))
        put(out, base + 16, "HH", TOTAL, TOTAL)
        append(base + 24, edge)
        put(out, base + 32, "HH", len(edge), len(edge))
        counts = np.array(struct.unpack_from("<HHI", source, base + 0x298)) + added
        put(out, base + 0x298, "HHI", *counts)
        put(out, base + 0x120, "f", float((1 / old.points[:, 3]).sum() + (1 / particle[:, 3]).sum()))
        put(out, base + 0x290, "f", float(edge["length"][edge["flag"] == 0xFFFE0000].mean()))

        def vector(key, values, count=TOTAL, base=base):
            put(out, base + key - 8, "II", count, count)
            append(base + key, values)

        vector(0x140, np.vstack((old.adj, adj)))
        for j in range(4):
            vector(0x150 + 16 * j, np.r_[old.neighbors[j], FIRST + links[j]].astype("<u2"))
        for offset, prior in zip((0x190, 0x1C8, 0x200), old.tables):
            vector(offset, np.vstack((prior, skin)))
        vector(0x248, np.vstack((old.quads, FIRST + faces)).astype("<u2"), 4 * (len(old.quads) + len(faces)))
        vector(0x268, np.vstack((old.state, rest)).T.copy(), 9 * TOTAL)
        for c in range(u32(source, base + 0x230)):
            entry = sys_ptr(source, base + 0x238) + 24 * c
            name = u32(source, entry)
            if name == 0xE4DF46D5:
                more = np.repeat(FREE, COLS)
            else:
                more = np.full(COUNT, int(np.median(old.channels[name])), dtype="u1")
            put(out, entry + 8, "II", TOTAL, TOTAL)
            append(entry + 16, np.concatenate((old.channels[name], more)))
    align(out)
    for base in LODS:
        trial = Lod(out, base)
        trial.check()
        trial.check_maps()
    return out


def coordinates(pos):
    # Parameterize the three shells at matching angle/height. Keep their radial
    # offsets in the render geometry instead of pulling each layer onto the cage.
    x, y, z = pos.T
    v = np.interp(-z, -Z, np.arange(ROWS))

    def radius(arr):
        return np.interp(v, np.arange(ROWS), arr)

    u = np.arctan2((y - radius(Y)) / radius(RY), x / radius(RX)) * COLS / (2 * np.pi) % COLS
    row, col = np.minimum(v.astype(int), ROWS - 2), u.astype(int) % COLS
    du, dv = u - np.floor(u), v - row
    a = row * COLS + col + FIRST
    b = row * COLS + (col + 1) % COLS + FIRST
    ids = np.column_stack([a, np.where(du > dv, b, a + COLS), b + COLS])
    w = np.column_stack([1 - np.maximum(du, dv), np.abs(du - dv), np.minimum(du, dv)])
    quant = np.rint(w * 255).astype(int)
    quant[np.arange(len(w)), w.argmax(1)] += 255 - quant.sum(1)
    return ids, quant


def hem(data, virt, cloth, outfit):
    pos, tri, streams, removed, ids = outfit.extract(data, virt, "hem")
    require(removed == {2: 4067, 3: 3250, 4: 3836} and len(pos) == 13912, "unexpected hem topology")
    # The 24k triangle slices in the static mesh duplicate vertex IDs across
    # their boundaries. Join only identical source IDs and retain every UV seam.
    ids, first, inv = np.unique(ids, return_index=True, return_inverse=True)
    inv = inv.ravel()
    require(len(ids) == 7182 and np.array_equal(pos, pos[first[inv]]), "hem position seam")
    for k, stream in streams.items():
        require(np.array_equal(stream, stream[first[inv]]), f"conflicting split attribute {k}")
        streams[k] = stream[first]
    pos = pos[first]
    tri = inv[tri]
    # Keep the three clothing layers in separate contiguous ranges.
    order = np.argsort(outfit.layers[ids], kind="stable")
    ids, pos = ids[order], pos[order]
    tri = np.argsort(order)[tri]
    streams = {k: v[order] for k, v in streams.items()}
    which = outfit.layers[ids]
    require(np.all(which[tri] == which[tri[:, :1]]), "triangle crosses layers")
    outfit.sizes = np.bincount(which)[1:].tolist()
    centers = pos[tri].mean(1)
    grid = np.rint(1023 * (centers - centers.min(0)) / np.ptp(centers, axis=0)).astype(np.uint32)
    morton = np.zeros(len(tri), np.uint32)
    for bit in range(10):
        for axis in range(3):
            morton |= (grid[:, axis] >> bit & 1) << (3 * bit + axis)
    tri = tri[np.lexsort((morton, which[tri[:, 0]]))]
    expanded = extend(cloth)
    cloth[:] = expanded
    lod = Lod(cloth, LODS[0])
    idx, weights = coordinates(pos)
    active = (pos[:, 2] < Z[0]) & ((lod.free[idx] * weights).sum(1) > 0)
    streams[20] = encode(streams[20], idx, weights, active)
    streams[21] = streams[21].astype("<u4")
    layers = {
        name: int((active & (outfit.layers[ids] == k)).sum())
        for k, name in enumerate(("skirt", "dress", "sweater"), 1)
    }
    require(sum(layers.values()) == int(active.sum()) and min(layers.values()) > 0, "missing layer")
    info = {
        "vertices": len(pos),
        "triangles": len(tri),
        "removed": removed,
        "bound": int(active.sum()),
        "layers": layers,
        "rows": ROWS,
        "columns": COLS,
    }
    return pos, tri, streams, removed, active, info
