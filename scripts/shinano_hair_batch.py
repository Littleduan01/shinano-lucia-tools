"""Combine the two fitted hair chunks in one draw, keeping the eight-slot model layout."""

import json
import struct

import numpy as np


def _combine_hair(data, virt):
    def pointer(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x50000000

    def gfx(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x60000000 + virt

    def uint(at):
        return struct.unpack_from("<I", data, at)[0]

    def align(payload):
        payload.extend(bytes(-len(payload) % 16))

    def append_buffer(header, payload):
        align(data)
        struct.pack_into("<Q", data, header + 24, 0x60000000 + len(data) - virt)
        struct.pack_into("<I", data, header + 8, len(payload) // 4)
        data.extend(payload)

    model = pointer(pointer(pointer(pointer(pointer(48)) + 80)))
    if struct.unpack_from("<H", data, model + 16)[0] != 8 or struct.unpack_from(
        "<8H", data, pointer(model + 32)
    ) != (1, 1, 2, 2, 2, 3, 4, 4):
        raise ValueError("Expected the eight near-LOD Shinano geometries")
    geometries = struct.unpack_from("<2Q", data, pointer(model + 8) + 48)
    headers = [pointer(ge - 0x50000000 + 8) for ge in geometries]
    holders = [pointer(ge - 0x50000000 + 64) for ge in geometries]
    vb = [gfx(v + 24) for v in headers]
    fmt = [pointer(v + 64) for v in headers]
    counts = [uint(f + 312) >> 10 for f in fmt]
    if counts != [18155, 2158] or any(uint(b + 108) != 2 for b in vb):
        raise ValueError("Unexpected hair vertex layout")
    # The bounding box and quantization grid of chunk 6 contain the whole hair.
    positions = []
    for b, n in zip(vb, counts):
        words = np.frombuffer(data, "<u8", n, b + 128).copy()
        xyz = np.column_stack(
            (
                ((words >> 16 & 65535) << 8) | (words & 255),
                ((words >> 32 & 65535) << 8) | (words >> 8 & 255),
                words >> 48,
            )
        )
        positions.append(
            xyz * np.frombuffer(data, "<f4", 3, b + 112) + np.frombuffer(data, "<f4", 3, b + 96)
        )
    origin = np.frombuffer(data, "<f4", 3, vb[0] + 96).copy()
    step = np.frombuffer(data, "<f4", 3, vb[0] + 112).copy()
    quantized = np.rint((positions[1] - origin) / step)
    if np.any(quantized < 0) or np.any(quantized > [16777215, 16777215, 65535]):
        raise ValueError("Secondary hair positions outside the primary grid")
    x, y, z = quantized.astype(np.uint64).T
    packed = (z << 48) | ((y >> 8) << 32) | ((x >> 8) << 16) | ((y & 255) << 8) | (x & 255)

    vertex = bytearray(data[vb[0] : vb[0] + 128])
    # (declaration slot, compressed header slot, element size)
    streams = [
        (0, 0, 8),
        (4, 2, 4),
        (16, 6, 4),
        (17, 7, 4),
        (20, 8, 4),
        (21, 9, 4),
        (24, 1, 4),
        (25, 12, 4),
        (26, 13, 4),
        (28, 3, 4),
        (29, 4, 4),
        (11, 19, 4),
    ]
    for decl, slot, size in streams:
        align(vertex)
        offset = len(vertex)
        for j in range(2):
            old = uint(fmt[j] + decl * 4)
            spec = uint(vb[j] + slot * 4)
            if (spec >> 8) * 2 != old or data[fmt[j] + 0xD0 + decl] != size:
                raise ValueError("Inconsistent hair stream declarations")
            at = vb[j] + old
            vertex.extend(
                packed.astype("<u8").tobytes()
                if j == 1 and decl == 0
                else data[at : at + counts[j] * size]
            )
        struct.pack_into("<I", vertex, slot * 4, (offset // 2 << 8) | (spec & 255))
        struct.pack_into("<I", data, fmt[0] + decl * 4, offset)
    align(vertex)
    struct.pack_into("<I", data, fmt[0] + 312, (sum(counts) << 10) | (uint(fmt[0] + 312) & 1023))

    descriptors, words, refs = [], [], []
    meshlets = triangles = remaps = 0
    buffers = [pointer(h) for h in holders]
    for j, header in enumerate(buffers):
        b = gfx(header + 24)
        nml = struct.unpack_from("<H", data, b)[0]
        nt, nr = struct.unpack_from("<II", data, b + 4)
        desc = np.frombuffer(data, "<u4", nml * 4, b + 12).copy().reshape(-1, 4)
        if remaps + nr > 65535 or triangles + nt > 65535 or meshlets + nml > 2048:
            raise ValueError("Combined meshlet table exceeds its packed fields")
        desc[:, 1] += np.uint32((triangles << 16) | remaps)
        descriptors.append(desc.astype("<u4").tobytes())
        start = b + 12 + nml * 16
        local = np.frombuffer(data, "<u4", nt, start).copy()
        words.append((local + np.uint32(meshlets << 21)).astype("<u4").tobytes())
        remap = np.frombuffer(data, "<u2", nr, start + 4 * nt).copy()
        if np.max(remap) >= counts[j]:
            raise ValueError("Hair meshlet vertex outside its chunk")
        refs.append((remap + np.uint16(sum(counts[:j]))).astype("<u2").tobytes())
        if j == 1:
            # Keep the spare draw valid while suppressing its duplicate primitives.
            v = local & 127
            data[start : start + nt * 4] = (
                ((local & 0xFFE00000) | v | (v << 7) | (v << 14)).astype("<u4").tobytes()
            )
        meshlets += nml
        triangles += nt
        remaps += nr
    index = bytearray(struct.pack("<III", 0x80000000 | meshlets, triangles, remaps))
    index.extend(b"".join(descriptors + words + refs))
    align(index)
    struct.pack_into("<Q", data, holders[0] + 8, meshlets | triangles << 16 | remaps << 40)
    append_buffer(headers[0], vertex)
    append_buffer(buffers[0], index)


def _restore_vertex_sharing(data, virt, glb):
    """Match fitted vertices by GLB identity, then spatially order the live triangles."""
    length = struct.unpack_from("<I", glb, 12)[0]
    doc = json.loads(glb[20 : 20 + length])
    mesh = next(m for m in doc["meshes"] if m["name"] == "shinano_Shinano_hair")
    acc = doc["accessors"][mesh["primitives"][0]["indices"]]
    view = doc["bufferViews"][acc["bufferView"]]
    original = np.frombuffer(
        glb,
        {5123: "<u2", 5125: "<u4"}[acc["componentType"]],
        acc["count"],
        28 + length + view.get("byteOffset", 0) + acc.get("byteOffset", 0),
    ).reshape(-1, 3)
    # The GLB importer numbers each 24,000-triangle slice by first occurrence.
    # Equal GLB indices identify the original seam even after ZDD quantization.
    ids = np.concatenate(
        [list(dict.fromkeys(part.ravel())) for part in (original[:24000], original[24000:])]
    )
    _, first, inv = np.unique(ids, return_index=True, return_inverse=True)
    canon = first[inv.ravel()]

    def pointer(offset):
        return struct.unpack_from("<Q", data, offset)[0] - 0x50000000

    def graphics_offset(offset):
        return struct.unpack_from("<Q", data, offset)[0] - 0x60000000 + virt

    def uint(offset):
        return struct.unpack_from("<I", data, offset)[0]

    drawable = pointer(pointer(48))
    model = pointer(pointer(pointer(drawable + 80)))
    geom = pointer(pointer(model + 8) + 6 * 8)
    holder, vb = pointer(geom + 64), pointer(geom + 8)
    ib, fmt = pointer(holder), pointer(vb + 64)
    at = graphics_offset(ib + 24)
    b = graphics_offset(vb + 24)
    n, nt, nr = struct.unpack_from("<H2xII", data, at)
    nv = uint(fmt + 312) >> 10
    if len(ids) != nv or len(original) != nt:
        raise ValueError("Combined mesh does not match the hair GLB")
    for s in (11, 16, 17, 20, 21, 24, 25, 26, 28, 29):
        stream = np.frombuffer(data, "<u4", nv, b + uint(fmt + 4 * s))
        if not np.array_equal(stream, stream[canon]):
            raise ValueError(f"Vertex identity conflicts with stream {s}")
    packed = np.frombuffer(data, "<u8", nv, b + 128)
    xyz = np.column_stack(
        (
            ((packed >> 16 & 65535) << 8) | (packed & 255),
            ((packed >> 32 & 65535) << 8) | (packed >> 8 & 255),
            packed >> 48,
        )
    )
    xyz = xyz * np.frombuffer(data, "<f4", 3, b + 112) + np.frombuffer(data, "<f4", 3, b + 96)
    if np.linalg.norm(xyz - xyz[canon], axis=1).max() > 0.00005:
        raise ValueError("Separate hair positions differ by more than 0.05 mm")
    desc = np.frombuffer(data, "<u4", 4 * n, at + 12).reshape(-1, 4)
    start = at + 12 + 16 * n
    words = np.frombuffer(data, "<u4", nt, start)
    refs = np.frombuffer(data, "<u2", nr, start + 4 * nt)
    local = np.column_stack((words & 127, words >> 7 & 127, words >> 14 & 127))
    triangles = refs[(desc[words >> 21, 1] & 65535)[:, None] + local]
    live = (
        (triangles[:, 0] != triangles[:, 1])
        & (triangles[:, 1] != triangles[:, 2])
        & (triangles[:, 0] != triangles[:, 2])
    )
    if not np.array_equal(original[live], ids[triangles[live]]):
        raise ValueError("Live source triangle order differs from the GLB")
    triangles = canon[triangles[live]]
    centers = xyz[triangles].mean(1)
    lo, hi = centers.min(0), centers.max(0)
    grid = np.rint((centers - lo) / np.maximum(hi - lo, 1e-10) * 1023).astype(np.uint32)
    # Morton order keeps nearby face centers adjacent as meshlets fill up.
    morton = np.zeros(len(grid), np.uint32)
    for bit in range(10):
        for axis in range(3):
            morton |= ((grid[:, axis] >> bit) & 1) << (3 * bit + axis)
    order = np.argsort(morton, kind="stable")
    output_desc, output_words, output_refs = [], [], []
    vertex_ids = {}
    local_tris = []

    def flush():
        ntris, nverts = len(local_tris), len(vertex_ids)
        if not ntris:
            return
        points = xyz[list(vertex_ids)]
        center = (points.max(0) + points.min(0)) * 0.5
        radius = np.linalg.norm(points - center, axis=1).max() * 1.05 + 0.02
        half = int(np.float16(radius).view("u2"))
        cx, cy, cz = (int(v) for v in np.rint(2047.5 + center * 16).clip(0, 4095))
        output_desc.append(
            (
                half << 16 | (ntris - 1) << 7 | (nverts - 1),
                len(output_words) << 16 | len(output_refs),
                cx | cy << 12,
                cz,
            )
        )
        tag = (len(output_desc) - 1) << 21
        output_words.extend(tag | a | b << 7 | c << 14 for a, b, c in local_tris)
        output_refs.extend(vertex_ids)
        vertex_ids.clear()
        local_tris.clear()

    for tri in triangles[order]:
        tri = tuple(int(v) for v in tri)
        if len(local_tris) == 128 or len(vertex_ids) + sum(v not in vertex_ids for v in tri) > 64:
            flush()
        local_tris.append(tuple(vertex_ids.setdefault(v, len(vertex_ids)) for v in tri))
    flush()
    nm, nt, nr = len(output_desc), len(output_words), len(output_refs)
    if nm > 2048 or nt > 65535 or nr > 65535:
        raise ValueError("New meshlets exceed the index field range")
    payload = bytearray(struct.pack("<III", 0x80000000 | nm, nt, nr))
    payload.extend(np.asarray(output_desc, "<u4").tobytes())
    payload.extend(np.asarray(output_words, "<u4").tobytes())
    payload.extend(np.asarray(output_refs, "<u2").tobytes())
    payload.extend(bytes(-len(payload) % 16))
    if len(payload) > uint(ib + 8) * 4:
        raise ValueError("Reordered index buffer exceeds the allocated space")
    data[at : at + len(payload)] = payload
    struct.pack_into("<I", data, ib + 8, len(payload) // 4)
    struct.pack_into("<Q", data, holder + 8, nm | nt << 16 | nr << 40)
    print(
        f"Joined {len(ids) - len(first)} shared vertices, {nt} live triangles, {nm} meshlets, {nr} vertex references"
    )


def repair_hair_batches(data, virt, glb_path):
    """Keep the material slots and fitted shape, and emit the near hair as one spatially ordered draw."""
    _combine_hair(data, virt)
    _restore_vertex_sharing(data, virt, glb_path.read_bytes())
