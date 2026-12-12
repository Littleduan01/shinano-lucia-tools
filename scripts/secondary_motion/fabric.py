"""Native cloth layout, attachment encoding and fitted accessory grids."""

import itertools
import struct

import numpy as np
from scipy.spatial.transform import Rotation

LODS = (0x20, 0x2C0)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def u32(b, at):
    return struct.unpack_from("<I", b, at)[0]


def sys_ptr(b, at):
    offset = struct.unpack_from("<Q", b, at)[0] - 0x50000000
    require(0 <= offset < len(b), f"invalid system pointer at {at:x}")
    return offset


class Lod:
    def __init__(self, data, base):
        self.base = base
        self.data = data
        self.n = u32(data, base + 16) & 65535
        require(self.n in (72, 192) and u32(data, 28) == 0x7D8F3DB3, "not the expected fabric")

        def array(offset, fmt, *shape):
            return np.frombuffer(data, fmt, int(np.prod(shape)), sys_ptr(data, base + offset)).reshape(shape)

        self.points = array(8, "<f4", self.n, 4)
        self.state = array(0x268, "<f4", 9, self.n).T
        self.quads = array(0x248, "<u2", u32(data, base + 0x240) // 4, 4)
        self.neighbors = [array(p, "<u2", self.n) for p in (0x150, 0x160, 0x170, 0x180)]
        self.adj = array(0x140, "<u2", self.n, 11)
        self.tables = [array(p, "u1", self.n, 40) for p in (0x190, 0x1C8, 0x200)]
        edge = np.dtype([("a", "<u2"), ("b", "<u2"), ("length", "<f4"), ("k", "<f4"), ("flag", "<u4")])
        self.edges = array(24, edge, u32(data, base + 32) & 65535)
        self.channels = {}
        for i in range(u32(data, base + 0x230)):
            at = sys_ptr(data, base + 0x238) + i * 24
            require(u32(data, at + 8) == self.n, "bad channel")
            self.channels[u32(data, at)] = np.frombuffer(data, "u1", self.n, sys_ptr(data, at + 16))
        self.free = self.channels[0xE4DF46D5]

    def check(self):
        p = self.points
        for offset in (0x268, 0x18):
            require(sys_ptr(self.data, self.base + offset) % 32 == 0, "unaligned cloth SIMD data")
        require(
            np.array_equal(p[:, :3], self.state[:, :3]) and np.array_equal(p[:, 3], self.state[:, 7]),
            "duplicate rest state disagrees",
        )
        require(np.isfinite(self.state).all() and np.all(p[:, 3] > 0), "invalid mass or frame")
        require(np.allclose(self.state[:, 8] * p[:, 3], 2, atol=2e-5), "fabric density changed")
        require(np.allclose(np.linalg.norm(self.state[:, 3:7], axis=1), 1, atol=0.0001), "bad rotation")
        mass = struct.unpack_from("<f", self.data, self.base + 0x120)[0]
        require(abs((1 / p[:, 3]).sum() - mass) < 1e-7, "total mass disagrees")
        e = self.edges
        live = e["a"] != e["b"]
        dist = np.linalg.norm(p[e["a"], :3] - p[e["b"], :3], axis=1)
        require(np.allclose(dist[live], e["length"][live], atol=1e-7), "constraint length mismatch")
        require(np.all(self.quads < self.n), "invalid quad indices")

    def check_maps(self, extra=None):
        """Check all three joint hash tables, including the group/slot control bytes."""
        for key, table in zip((0x190, 0x1C8, 0x200), self.tables, strict=True):
            b, loc = self.data, self.base + key
            groups, count = struct.unpack_from("<II", b, loc + 24)
            at = sys_ptr(b, loc + 32)
            require(u32(b, loc + 40) == 0x10000 + count, "cloth map count")
            found = {}
            for block in range(groups):
                ptr = at + block * 144
                for i, control in enumerate(b[ptr : ptr + 16]):
                    if control == 128:
                        continue
                    joint, value = struct.unpack_from("<II", b, ptr + 16 + i * 8)
                    require(
                        control == joint & 127 and ((joint >> 7) & (groups - 1)) == block,
                        "cloth bone is not in its primary bucket",
                    )
                    found[joint] = value
            require(
                len(found) == count and sorted(found.values()) == list(range(count)),
                "non-unique cloth map entries",
            )
            require(set(table[:, :32].copy().view("<u4").ravel()) <= found.keys(), "unmapped cloth joint")
            if extra is not None:
                require(extra in found, "missing head joint")

    def register(self, bone, ids):
        """Fill one previously unused slot per map without moving existing entries."""
        self.check_maps()
        for key, table in zip((0x190, 0x1C8, 0x200), self.tables, strict=True):
            b, loc = self.data, self.base + key
            groups, count = struct.unpack_from("<II", b, loc + 24)
            at = sys_ptr(b, loc + 32) + ((bone >> 7) & (groups - 1)) * 144
            if any(b[at + i] != 128 and u32(b, at + 16 + i * 8) == bone for i in range(16)):
                table[:, :32].view("<u4")[ids, 0] = bone
                continue
            slot = b[at : at + 16].index(128)
            b[at + slot] = bone & 127
            struct.pack_into("<II", b, at + 16 + 8 * slot, bone, count)
            struct.pack_into("<I", b, loc + 28, count + 1)
            struct.pack_into("<I", b, loc + 40, 0x10000 + count + 1)
            table[:, :32].view("<u4")[ids, 0] = bone
        self.check_maps(bone)

    def fit(self, indices, target, bone_hashes, freedom):
        """Keep the retail topology, maps, batch order and the other islands intact."""
        self.check()
        ids = np.asarray(indices, int)
        inside = np.zeros(self.n, bool)
        inside[ids] = True
        e = self.edges
        used = inside[e["a"]] & (e["a"] != e["b"])
        require(np.all(inside[e["a"]] == inside[e["b"]]), "island has external constraints")
        touches = inside[self.quads].sum(axis=1)
        require(np.all((touches == 0) | (touches == 4)), "island has shared faces")
        faces = self.quads[touches == 4]
        old = self.points[:, :3].astype(float)
        self.points[ids, :3] = target
        p = self.points[:, :3].astype(float)
        self.state[ids, :3] = p[ids]

        # Rest quaternions are world-to-local. Transport each old frame using its
        # own two neighbor axes (the corner particles have different conventions).
        def axes(x):
            v0, v1, u0, u1 = (x[link[ids]] for link in self.neighbors)

            def norm(t):
                lengths = np.linalg.norm(t, axis=1)
                require(np.min(lengths) > 1e-8, "collapsed cloth axis")
                return t / lengths[:, None]

            right = norm(v0 - v1)
            front = norm(np.cross(right, u0 - u1))
            return np.stack([right, np.cross(front, right), front], axis=1)

        delta = axes(old).transpose(0, 2, 1) @ axes(p)
        rot = Rotation.from_quat(self.state[ids, 3:7]) * Rotation.from_matrix(delta)
        self.state[ids, 3:7] = rot.as_quat()

        area = np.zeros(self.n)
        q = p[faces]
        np.add.at(
            area, faces, (np.linalg.norm(np.cross(q[:, 2] - q[:, 0], q[:, 3] - q[:, 1]), axis=1) / 8)[:, None]
        )
        require(min(area[ids]) > 1e-7, "collapsed fabric patch")
        self.state[ids, 8] = area[ids]
        self.points[ids, 3] = self.state[ids, 7] = 2 / area[ids]
        struct.pack_into("<f", self.data, self.base + 0x120, float((1 / self.points[:, 3]).sum()))
        lengths = np.linalg.norm(p[e["a"]] - p[e["b"]], axis=1)
        e["length"][used] = lengths[used]
        stretch = e["flag"] == 0xFFFE0000
        struct.pack_into("<f", self.data, self.base + 0x290, float(lengths[stretch].mean()))

        # Refit distances to authored pin anchors. The third u16 is 0xffff on pins.
        anchor = self.adj[ids, 3]
        require(np.all(inside[anchor]), "other anchor")
        movable = self.adj[ids, 2] != 65535
        require(np.all((np.array(freedom) != 0) == movable), "changed pin set")
        free_ids = ids[movable]
        pins = anchor[movable]
        ratio = np.linalg.norm(p[free_ids] - p[pins], axis=1) / np.linalg.norm(
            old[free_ids] - old[pins], axis=1
        )
        self.adj[free_ids, 2] = np.clip(np.rint(self.adj[free_ids, 2] * ratio), 1, 65534)
        self.free[ids] = freedom
        self.adj[ids, 0] = np.rint(np.asarray(freedom) * 655.0 / 255)
        for table, bone in zip(self.tables, bone_hashes, strict=True):
            hashes = table[:, :32].view("<u4")
            require(np.any(hashes == bone), f"unknown fabric joint {bone:08x}")
            # Keep all unweighted slots valid even on tables without a null key.
            hashes[ids, 0] = bone
            table[ids, 32:] = 0
            table[ids, 32] = 255
        self.check()
        return faces


def ribbon_grid():
    # Centers and half widths measured in mm on the fitted left B tail.
    centers = np.array(
        [[4, -33, 445], [11, -38, 435], [17, -44, 425], [24, -49, 415], [31, -53, 405], [39, -57, 395]], float
    )
    half = np.array([3.6, 9.5, 14, 16.5, 13, 7.5])
    across = np.array([0.82, 0.21, 0.532])
    grid = centers[:, None, :] + half[:, None, None] * np.array([-1, 1])[None, :, None] * across
    return grid.reshape(-1, 3) / 1000


def tail_grid():
    # 54/55 are fixed at Tail4, 46/47 are the free end. Preserve the bend
    # of the distal tail in the rest lengths rather than simulating a straight rope.
    centers = np.array(
        [[2, 511, -656], [54, 365, -644], [45, 248, -530], [10, 213, -382], [-17, 213, -231]], float
    )
    side = np.array(
        [[0.92, 0.39, -0.1], [0.98, 0.05, -0.16], [0.98, 0, 0.18], [0.98, 0, 0.18], [0.99, 0, 0.11]]
    )
    return (centers[:, None, :] + 22 * side[:, None, :] * np.array([-1, 1])[None, :, None]).reshape(
        -1, 3
    ) / 1000


def ear_grid(side):
    # Rows run down from the tips. Swap columns as we mirror to preserve the face winding.
    center = np.array([[127, -65, 837], [111, -54, 803], [86, -42, 777], [72, -28, 751]], float)
    half = np.array([[6, 2, 0], [25, 10, 0], [44, 18, 0], [52, 21, 0]], float)
    q = center[:, None, :] + side * np.array([-1, 1])[None, :, None] * half[:, None, :]
    q[:, :, 0] *= side
    return q.reshape(-1, 3) / 1000


def right_grid():
    # Second ribbon has five rather than six pairs in its native strip.
    src = ribbon_grid().reshape(6, 2, 3)
    rows = np.array(
        [
            src[5],
            0.75 * src[4] + 0.25 * src[3],
            0.5 * (src[2] + src[3]),
            0.75 * src[1] + 0.25 * src[2],
            src[0],
        ]
    )
    rows[:, :, 0] *= -1
    return rows.reshape(-1, 3)


def project(points, grid, faces):
    """Closest point and barycentrics. Test both triangles and their boundary edges."""
    choices = []
    for face in faces:
        for indices in (face[[0, 1, 2]], face[[0, 2, 3]]):
            a, b, c = grid[indices]
            uv = (points - a) @ np.linalg.pinv(np.stack([b - a, c - a]))
            weights = np.column_stack([1 - uv.sum(1), uv])
            candidates = [weights]
            for i, j in itertools.combinations(range(3), 2):
                start, end = grid[indices[[i, j]]]
                d = end - start
                t = np.clip((points - start) @ d / (d @ d), 0, 1)
                w = np.zeros_like(weights)
                w[:, i], w[:, j] = 1 - t, t
                candidates.append(w)
            for w in candidates:
                dist = np.linalg.norm(points - w @ grid[indices], axis=1)
                dist[w.min(1) < 0] = np.inf
                choices.append((dist, indices, w))
    best = np.argmin(np.stack([d for d, _, _ in choices]), axis=0)
    idx = np.stack([x for _, x, _ in choices])[best]
    w = np.stack([w for _, _, w in choices])[best, np.arange(len(best))]
    quant = np.rint(w * 255).astype(int)
    quant[np.arange(len(best)), w.argmax(1)] += 255 - quant.sum(1)
    return idx.astype(int), quant


def encode(joints, indices, weights, enabled):
    require((joints < 4096).all() and (indices >= 0).all() and (indices < 4095).all(), "index out of range")
    require((weights >= 0).all() and (weights.sum(1) == 255).all(), "invalid cloth weight")
    raw = joints.astype("<u4")
    raw[enabled, :3] |= (indices[enabled].astype("<u4") + 1) << 20 | weights[enabled].astype("<u4") << 12
    raw[enabled, 3] |= np.uint32(0xB2100000)
    return raw


def decode(raw):
    active = raw[:, 3] >> 12 != 0
    joints = raw & 4095
    idx = (raw[:, :3] >> 20).astype(int) - 1
    weights = ((raw[:, :3] >> 12) & 255).astype(int)
    idx[~active] = 0
    weights[~active] = [255, 0, 0]
    require(np.array_equal(encode(joints, idx, weights, active), raw), "joint roundtrip failed")
    return idx, weights, active
