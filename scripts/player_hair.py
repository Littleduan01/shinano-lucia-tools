"""Preserve the tested inner-hair cut when generating a fresh near drawable."""
import struct

import numpy as np


def collapse_inner(data, virt):
    def ptr(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x50000000

    def u32(at):
        return struct.unpack_from("<I", data, at)[0]

    drawable = ptr(ptr(48))
    model = ptr(ptr(ptr(drawable + 80)))
    count = struct.unpack_from("<H", data, model + 16)[0]
    total = 0
    for i in range(count):
        material = struct.unpack_from("<H", data, ptr(model + 32) + 2 * i)[0]
        if material != 4:
            continue
        geom = ptr(ptr(model + 8) + 8 * i)
        vb = ptr(geom + 8)
        vertices = u32(ptr(vb + 64) + 312) >> 10
        blob = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000
        origin = np.frombuffer(data, "<f4", 3, blob + 96).copy()
        step = np.frombuffer(data, "<f4", 3, blob + 112).copy()
        packed = np.frombuffer(data, "<u8", vertices, blob + 128).copy()
        pos = np.column_stack([((packed >> 16 & 65535) << 8) | (packed & 255),
                               ((packed >> 32 & 65535) << 8) | (packed >> 8 & 255),
                               packed >> 48]) * step + origin

        ib = ptr(ptr(geom + 64))
        iblob = virt + struct.unpack_from("<Q", data, ib + 24)[0] - 0x60000000
        meshlets = struct.unpack_from("<H", data, iblob)[0]
        triangles = struct.unpack_from("<I", data, iblob + 4)[0]
        start = iblob + 12 + 16 * meshlets
        words = np.frombuffer(data, "<u4", triangles, start).copy()
        remap_at = struct.unpack_from("<I", data, iblob + 8)[0]
        remap = np.frombuffer(data, "<u2", remap_at, start + 4 * triangles).copy()
        desc = np.frombuffer(data, "<u4", meshlets * 4, iblob + 12).reshape(meshlets, 4)
        first = (desc[:, 1] & 65535).astype(np.int64)
        first[1:] += np.cumsum(np.diff(first) < 0) * 65536
        local = np.column_stack((words & 127, (words >> 7) & 127, (words >> 14) & 127))
        tri = pos[remap[first[words >> 21, None] + local]]
        center = tri.mean(1)
        normal = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)

        hit = (center[:, 2] > 0.45) & (center[:, 1] < -0.05) & (normal[:, 1] > 0.15)
        if not hit.any():
            print(f"geometry {i}: nothing to collapse")
            continue
        v0 = words[hit] & 127
        words[hit] = (words[hit] & np.uint32(0xFFE00000)) | (v0 << 14) | (v0 << 7) | v0
        data[start:start + 4 * triangles] = words.astype("<u4").tobytes()
        print(f"geometry {i}: collapsed {int(hit.sum())} of {triangles} triangles "
              f"({hit.mean() * 100:.1f}%)")
        total += int(hit.sum())

    if total != 447:
        raise ValueError(f"Unexpected inner hair triangle count: {total}")
