"""Preserve fitted vertices and seams while building native secondary-motion draws."""

import struct

import numpy as np
from scipy.spatial import cKDTree
from shinano_outfit_fit import meshlet_triangles

from .fabric import decode, encode, project, require, sys_ptr, u32

SYS, GFX = 0x50000000, 0x60000000
SECMO = 0x84AF5C61


def put(b, at, fmt, *values):
    struct.pack_into("<" + fmt, b, at, *values)


def align(b):
    b.extend(bytes(-len(b) % 16))


def wide_shader(system, group, reference, marker=0x3E4CCD15):
    """Append a private copy of the costume material with the ped_standard_secmo effect."""
    shaders = sys_ptr(system, group + 16)
    count = struct.unpack_from("<H", system, group + 24)[0]
    original = sys_ptr(system, shaders + 16)
    params = sys_ptr(system, original + 32)
    require(count == 5 and u32(system, original) == 0x7574B09B, "unexpected material layout")
    ref = Geometry(reference, 36336, 0)
    other = sys_ptr(reference, ref.shader + 32)
    require(
        u32(reference, ref.shader) == SECMO
        and reference[other : other + 360] == system[params : params + 360],
        "incompatible effect parameters",
    )
    cb = sys_ptr(system, original + 8)
    tex = sys_ptr(system, original + 16)
    require(
        tex - cb == 232 and original - tex == 56 and u32(system, cb + 8) == 0x3E4CCD12,
        "unexpected costume constants",
    )
    # Material placement expects the constant block and texture array to be contiguous.
    new = len(system)
    system.extend(system[cb : original + 64])
    sh = new + original - cb
    put(system, new, "QI", SYS + new + 8, marker)
    put(system, sh, "I", SECMO)
    put(system, sh + 8, "QQ", SYS + new, SYS + new + tex - cb)
    new_array = len(system)
    system.extend(system[shaders : shaders + count * 8])
    system.extend(struct.pack("<Q", SYS + sh))
    put(system, group + 16, "QHH", SYS + new_array, count + 1, count + 1)
    align(system)
    return count


class Geometry:
    def __init__(self, data, virt, index):
        self.b = data
        self.virt = virt

        def p(at):
            return sys_ptr(data, at)

        d = p(p(48))
        self.sg = p(d + 16)
        self.model = m = p(p(p(d + 80)))
        self.material_at = p(m + 32) + 2 * index
        self.material = struct.unpack_from("<H", data, self.material_at)[0]
        self.shader = p(p(self.sg + 16) + 8 * self.material)
        self.bounds = p(m + 24) + 32 * (index + 1)
        self.geom = p(p(m + 8) + 8 * index)
        self.holder = p(self.geom + 64)
        self.vb, self.ib = p(self.geom + 8), p(self.holder)
        self.fmt = p(self.vb + 64)
        self.n = u32(data, self.fmt + 312) >> 10
        self.base, self.faces = [virt + u32(data, header + 24) - GFX for header in (self.vb, self.ib)]
        require(min(self.base, self.faces) >= virt, "invalid buffer offset")
        self.words, self.tri = meshlet_triangles(data, self.faces)
        require(self.tri.max() < self.n, "vertex reference out of range")
        self.live = np.all(self.tri != np.roll(self.tri, 1, axis=1), axis=1)

    def stream(self, slot, dtype="u1"):
        size = self.b[self.fmt + 208 + slot]
        offset = u32(self.b, self.fmt + slot * 4)
        require(
            size > 0 and offset + self.n * size <= u32(self.b, self.vb + 8) * 4,
            f"stream {slot} exceeds buffer",
        )
        return np.frombuffer(
            self.b, dtype, self.n * size // np.dtype(dtype).itemsize, self.base + offset
        ).reshape(self.n, -1)

    def positions(self):
        require(u32(self.b, self.base + 108) == 2, "requires standard XYZ ordering")
        w = self.stream(0, "<u8").ravel()
        q = np.column_stack(
            (((w >> 16 & 65535) << 8) | (w & 255), ((w >> 32 & 65535) << 8) | (w >> 8 & 255), w >> 48)
        )
        return q * np.frombuffer(self.b, "<f4", 3, self.base + 112) + np.frombuffer(
            self.b, "<f4", 3, self.base + 96
        )

    def remove(self, selection):
        """Collapse selected primitives without changing IDs in any other draw."""
        w = self.words[selection]
        self.words[selection] = (w & 0xFFE00000) | (w & 127) * 16513


def gather(data, virt, slots, source, tolerance=0.000035):
    """Use one source ID for all split copies, retaining all corners' UVs and normals."""
    tree = cKDTree(source)
    arrays = {k: [] for k in (4, 11, 16, 17, 20, 21, 24, 25, 26, 28, 29)}
    ids, triangles, removed = [], [], {}
    for slot in slots:
        g = Geometry(data, virt, slot)
        distance, match = tree.query(g.positions())
        hit = (distance < tolerance)[g.tri].sum(1)
        require(not ((hit > 0) & (hit < 3) & g.live).any(), f"partial triangle in {slot}")
        chosen = (hit == 3) & g.live
        if not chosen.any():
            continue
        ix, remapped = np.unique(g.tri[chosen].ravel(), return_inverse=True)
        triangles.append(remapped.reshape(-1, 3) + sum(map(len, ids)))
        ids.append(match[ix])
        for k, buffer in arrays.items():
            buffer.append(g.stream(k)[ix].copy())
        g.remove(chosen)
        removed[slot] = int(chosen.sum())
    indices = np.concatenate(ids)
    require(len(set(indices)) == len(source), "missing source vertices")
    return source[indices], np.vstack(triangles), {k: np.vstack(v) for k, v in arrays.items()}, removed


def meshlets(pos, triangles, margin=0.06):
    desc, words, refs = [], [], []
    batch, vertices = [], {}

    def flush():
        if not batch:
            return
        points = pos[list(vertices)]
        center = (points.max(0) + points.min(0)) * 0.5
        rad = np.linalg.norm(points - center, axis=1).max() * 1.05 + margin
        half = int(np.float16(rad).view("u2"))
        cx, cy, cz = map(int, np.rint(2047.5 + center * 16).clip(0, 4095))
        tag = len(desc) << 21
        desc.append(
            [
                half << 16 | (len(batch) - 1) << 7 | (len(vertices) - 1),
                len(words) << 16 | len(refs),
                cx | cy << 12,
                cz,
            ]
        )
        words.extend(tag | i | j << 7 | k << 14 for i, j, k in batch)
        refs.extend(vertices)
        batch.clear()
        vertices.clear()

    for tri in triangles:
        if len(batch) == 128 or len(vertices) + sum(t not in vertices for t in tri) > 64:
            flush()
        batch.append(tuple(vertices.setdefault(t, len(vertices)) for t in tri))
    flush()
    nm, nt, nr = len(desc), len(words), len(refs)
    require(0 < nm < 2048 and nt < 65536 and nr < 65536, "meshlet overflow")
    blob = bytearray(struct.pack("<III", 0x80000000 | nm, nt, nr))
    for array, typ in [(desc, "<u4"), (words, "<u4"), (refs, "<u2")]:
        blob.extend(np.asarray(array, typ).tobytes())
    align(blob)
    return blob, nm | nt << 16 | nr << 40


def vertices(system, fmt, pos, streams):
    lo = pos.min(0).astype("<f4")
    step = np.maximum((pos.max(0) - lo) / [16777215, 16777215, 65535], 1e-9).astype("<f4")
    x, y, z = np.rint((pos - lo) / step).clip(0, [16777215, 16777215, 65535]).astype("<u8").T
    packed = (z << 48) | ((y >> 8) << 32) | ((x >> 8) << 16) | ((y & 255) << 8) | (x & 255)
    streams = dict(streams)
    streams[0] = packed.reshape(-1, 1)
    # Declaration index -> packed header slot, header type, vertex format code
    layout = {
        0: (0, 0x42, 0x10),
        4: (2, 0x21, 0x29),
        11: (19, 0x27, 0x18),
        16: (6, 0x26, 0x1C),
        17: (7, 0x26, 0x1C),
        20: (8, 0x8C, 3),
        21: (9, 0x8C, 3),
        24: (1, 0x26, 0x1C),
        25: (12, 0x26, 0x1C),
        26: (13, 0x26, 0x1C),
        28: (3, 0x28, 0x26),
        29: (4, 0x28, 0x26),
    }
    blob = bytearray(128)
    put(blob, 92, "I3fI3ff", 512, *lo, 2, *step, 4.0)
    stride = 0
    for j, (k, typ, enc) in layout.items():
        align(blob)
        at = len(blob)
        width = streams[j].nbytes // len(pos)
        require(width == (16 if j in (20, 21) else 8 if j == 0 else 4), "wrong stream width")
        put(blob, 4 * k, "I", (at // 2) << 8 | typ)
        put(system, fmt + 4 * j, "I", at)
        system[fmt + 208 + j] = width
        system[fmt + 260 + j] = enc
        blob.extend(streams[j].tobytes())
        stride += width
    align(blob)
    put(system, fmt + 312, "I", (len(pos) << 10) | (stride << 2) | 1)
    return blob


def bind(pos, streams, cloth, faces, movable, *, ear=False):
    grid = cloth.points[:, :3].astype(float)
    indices, weights = project(pos, grid, faces)
    projected = (grid[indices] * weights[:, :, None]).sum(1) / 255
    distances = np.linalg.norm(pos - projected, axis=1)
    if ear:
        movable &= (cloth.free[indices] * weights).sum(1) > 0
        movable &= distances < 0.035
    streams[20] = encode(streams[20], indices, weights, movable)
    streams[21] = streams[21].astype("<u4")
    decode(streams[20])
    return np.round(np.percentile(distances[movable], [50, 95, 100]) * 1000, 4).tolist()
