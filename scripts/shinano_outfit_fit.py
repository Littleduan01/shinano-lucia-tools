"""Fit the Shinano mesh over the original wardrobe, leaving that wardrobe intact."""
import os
from pathlib import Path
import struct

import numpy as np


def smooth(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3 - 2 * t)


def meshlet_triangles(data, iblob):
    count = struct.unpack_from("<H", data, iblob)[0]
    triangles, refs = struct.unpack_from("<II", data, iblob + 4)
    descriptors = np.frombuffer(data, "<u4", count * 4, iblob + 12).reshape(count, 4)
    start = iblob + 12 + 16 * count
    words = np.frombuffer(data, "<u4", triangles, start)
    remap = np.frombuffer(data, "<u2", refs, start + 4 * triangles)
    first = (descriptors[:, 1] & 65535).astype(np.int64)
    first[1:] += np.cumsum(np.diff(first) < 0) * 65536
    local = np.column_stack((words & 127, (words >> 7) & 127, (words >> 14) & 127))
    return words, remap[first[words >> 21, None] + local]


def hide_inside_boot(data, iblob, material, rest, costume_u):
    """Cull skin and tights below the boot opening, in the original bind pose."""
    words, vertices = meshlet_triangles(data, iblob)
    center = rest[vertices].mean(axis=1)
    hidden = (center[:, 2] < -.909) | ((center[:, 1] < .020) & (center[:, 2] < -.850))
    if material == 2:
        # The tights occupy the far-right UV island. Leather, buckles and
        # straps below the ankles all sample separate islands to its left.
        hidden &= (costume_u[vertices] > .85).all(axis=1)
    # Keep the meshlet layout and its primitive indices, collapsing each
    # covered triangle to its own first vertex.
    vertex = words[hidden] & 127
    meshlet = words[hidden] & np.uint32(0xffe00000)
    words[hidden] = meshlet | (vertex << 14) | (vertex << 7) | vertex


def fit(data, virt, bind_offsets=None, *, smooth_near_face=False):
    """Refit the existing face placement, coat panels and footwear in model space."""
    grid = Path(os.environ.get("SHINANO_WORKSPACE", Path(__file__).resolve().parents[1])) / "exports/shinano/garment_clearance.npz"
    with np.load(grid, allow_pickle=False) as archive:
        ease = archive["ease"]
        clearance = archive["clearance"]
    if ease.shape != (49, 100) or clearance.shape != ease.shape:
        raise ValueError("Unexpected hip clearance grid")
    def q(at):
        return struct.unpack_from("<Q", data, at)[0]
    def ptr(at):
        return q(at) - 0x50000000
    def u32(at):
        return struct.unpack_from("<I", data, at)[0]
    dr = ptr(ptr(48))
    model = ptr(ptr(ptr(dr + 80)))
    bounds = ptr(model + 24)
    count = struct.unpack_from("<H", data, model + 16)[0]
    minima, maxima = [], []
    for i in range(count):
        material = struct.unpack_from("<H", data, ptr(model + 32) + 2 * i)[0]
        geom = ptr(ptr(model + 8) + 8 * i)
        vb = ptr(geom + 8)
        n = u32(ptr(vb + 64) + 312) >> 10
        blob = virt + q(vb + 24) - 0x60000000
        if u32(blob + 108) != 2:
            raise ValueError("Unsupported axis order on generated Shinano mesh")
        origin = np.frombuffer(data, "<f4", 3, blob + 96).copy()
        step = np.frombuffer(data, "<f4", 3, blob + 112).copy()
        w = np.frombuffer(data, "<u8", n, blob + 128).copy()
        packed = np.column_stack([((w >> 16 & 65535) << 8) | (w & 255),
                                  ((w >> 32 & 65535) << 8) | (w >> 8 & 255), w >> 48])
        pos = packed * step + origin
        if material in (1, 2):
            ib = ptr(ptr(geom + 64))
            iblob = virt + q(ib + 24) - 0x60000000
            costume_u = None
            if material == 2:
                uv_offset = u32(ptr(vb + 64) + 28 * 4)
                uv = np.frombuffer(data, "<i2", 2 * n, blob + uv_offset).reshape(n, 2)
                costume_u = (uv[:, 0] / 8.0 - 520) / 496
            hide_inside_boot(data, iblob, material, pos, costume_u)
        if material in (3, 4):
            pos[:, 1] += .063  # Undo the original rigid face/hair fit.
        if bind_offsets is not None and i in bind_offsets:
            pos += bind_offsets[i]
        x, y, z = pos.copy().T
        neck = smooth((z - .345) / .158) * smooth((.23 - np.abs(x)) / .09)
        pos[:, 1] -= .039 * neck
        pos[:, 2] -= .010 * neck
        if material in (1, 2):
            foot = smooth((-.78 - z) / .13)
            side = np.sign(x)
            pos[:, 0] += foot * (.013 * side + .22 * (x - side * .145))
            pos[:, 1] += foot * (-.020 + .09 * (y + .015))
            pos[:, 2] += foot * .032 * smooth((z + 1.06) / .035)
        if material == 2:
            # The original flip-flop strap rises through the center of the
            # leather vamp. Give the upper clearance while pinning the sole
            # and tapering the adjustment to zero before the boot collar.
            vamp = (smooth((z + 1.047) / .038) * smooth((.068 - y) / .060)
                    * smooth((-.800 - z) / .075) * (costume_u < .85))
            pos[:, 2] += .048 * vamp
            angle = (np.arctan2(y + .015, x) + np.pi) * 100 / (2 * np.pi)
            a = np.rint(angle).astype(int) % 100
            h = np.clip(np.rint((z + .235) / .008).astype(int), 0, 48)
            radius = np.hypot(x, y + .015)
            weight = (smooth((z + .235) / .03) * smooth((.155 - z) / .04)
                      * smooth((radius - .09) / .06) * smooth((.36 - radius) / .065))
            sector = smooth((22 - np.minimum(abs(angle - 12), 100 - abs(angle - 12))) / 10)
            gap = np.maximum(0, clearance[h, a] - radius) * .93
            shift = weight * np.maximum(ease[h, a], np.minimum(.135, gap) * sector)
            pos[:, 0] += shift * x / np.maximum(radius, .001)
            pos[:, 1] += shift * (y + .015) / np.maximum(radius, .001)
        lo = pos.min(0).astype("<f4")
        hi = pos.max(0)
        step = np.maximum((hi - lo) / [16777215, 16777215, 65535], [1e-8, 1e-8, 1e-6]).astype("<f4")
        xq, yq, zq = np.rint((pos - lo) / step).clip(0, [16777215, 16777215, 65535]).astype(np.uint64).T
        words = (zq << 48) | ((yq >> 8) << 32) | ((xq >> 8) << 16) | ((yq & 255) << 8) | (xq & 255)
        data[blob + 96:blob + 108] = lo.tobytes()
        data[blob + 112:blob + 124] = step.tobytes()
        data[blob + 128:blob + 128 + 8 * n] = words.astype("<u8").tobytes()
        ib = ptr(ptr(geom + 64))
        iblob = virt + q(ib + 24) - 0x60000000
        if smooth_near_face and material == 3:
            _, face_triangles = meshlet_triangles(data, iblob)
            fitted = np.column_stack((xq, yq, zq)) * step + lo
            normal_offset = u32(ptr(vb + 64) + 16)
            normals = np.frombuffer(data, "<u4", n, blob + normal_offset)
            smooth_face_shell(fitted, normals, face_triangles)
        meshlets = struct.unpack_from("<H", data, iblob)[0]
        triangles, refs = struct.unpack_from("<II", data, iblob + 4)
        remap = np.frombuffer(data, "<u2", refs, iblob + 12 + 16 * meshlets + 4 * triangles)
        wrap, previous = 0, 0
        for j in range(meshlets):
            at = iblob + 12 + 16 * j
            w0, w1, w2, w3 = struct.unpack_from("<4I", data, at)
            start = w1 & 65535
            if start < previous:
                wrap += 65536
            previous = start
            points = pos[remap[wrap + start:wrap + start + (w0 & 127) + 1]]
            center = (points.max(0) + points.min(0)) * .5
            rad = np.linalg.norm(points - center, axis=1).max() * 1.05 + .02
            half = int(np.float16(rad).view("u2")) & 32767
            cx, cy, cz = np.rint(2047.5 + center * 16).clip(0, 4095).astype(int)
            struct.pack_into("<4I", data, at, (w0 & 0x8000FFFF) | (half << 16), w1,
                             (w2 & 0xFF000000) | int(cx | cy << 12), (w3 & ~4095) | int(cz))
        minima.append(lo)
        maxima.append(hi)
        struct.pack_into("<3f", data, bounds + (i + 1) * 32, *lo)
        struct.pack_into("<3f", data, bounds + (i + 1) * 32 + 16, *hi)
    lo, hi = np.min(minima, axis=0), np.max(maxima, axis=0)
    struct.pack_into("<3f", data, bounds, *lo)
    struct.pack_into("<3f", data, bounds + 16, *hi)
    lo, hi = lo + [0, 0, 1], hi + [0, 0, 1]
    struct.pack_into("<3f", data, dr + 48, *lo)
    struct.pack_into("<3f", data, dr + 64, *hi)
    struct.pack_into("<4f", data, dr + 32, *((lo + hi) * .5), np.linalg.norm(hi - lo) * .5 + .1)


def _sgn(x):
    return np.where(x >= 0, 1.0, -1.0)


def _decode_octa(words):
    ix = (words & 1023).astype(np.float64)
    iy = ((words >> 10) & 1023).astype(np.float64)
    ox = ix / 1023.0 * 2.0 - 1.0
    oy = iy / 1023.0 * 2.0 - 1.0
    nz = 1.0 - np.abs(ox) - np.abs(oy)
    neg = nz < 0
    if neg.any():
        nx, ny = ox.copy(), oy.copy()
        ox = np.where(neg, (1.0 - np.abs(ny)) * _sgn(nx), nx)
        oy = np.where(neg, (1.0 - np.abs(nx)) * _sgn(ny), ny)
    v = np.column_stack([ox, oy, nz])
    v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    return v


def _encode_octa(n):
    v = n / np.maximum(np.abs(n).sum(1, keepdims=True), 1e-12)
    nx, ny, nz = v[:, 0], v[:, 1], v[:, 2]
    neg = nz < 0
    ox = np.where(neg, (1.0 - np.abs(ny)) * _sgn(nx), nx)
    oy = np.where(neg, (1.0 - np.abs(nx)) * _sgn(ny), ny)
    ix = np.clip(np.rint((ox * 0.5 + 0.5) * 1023), 0, 1023).astype(np.uint32)
    iy = np.clip(np.rint((oy * 0.5 + 0.5) * 1023), 0, 1023).astype(np.uint32)
    return np.uint32(1 << 31) | np.uint32(512 << 20) | (iy << 10) | ix


def smooth_face_shell(pos, normals, triangles):
    # Identify the continuous head surface through welded positions; eyes, lashes,
    # teeth and mouth cards are separate surfaces of the same draw.
    coords, weld = np.unique(pos, axis=0, return_inverse=True)
    weld = weld.ravel()
    triangles = weld[triangles]
    neighbors = [set() for _ in coords]
    for a, b, c in triangles:
        neighbors[a].update((b, c))
        neighbors[b].update((a, c))
        neighbors[c].update((a, b))
    # The crown and jaw are part of the same skin shell on the source mesh.
    crown = int(np.argmax(coords[:, 2]))
    shell = np.zeros(len(coords), dtype=bool)
    queue = [crown]
    shell[crown] = True
    while queue:
        for v in neighbors[queue.pop()]:
            if not shell[v]:
                shell[v] = True
                queue.append(v)
    skin = shell[weld]
    if skin.sum() != 2574:
        raise ValueError(f"Unexpected near-LOD face shell ({skin.sum()} vertices)")
    tri = triangles[shell[triangles[:, 0]]]
    corners = coords[tri]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    units = cross / np.maximum(np.linalg.norm(cross, axis=1)[:, None], 1e-20)
    accum = np.zeros_like(coords)
    for i in range(3):
        x = corners[:, (i + 1) % 3] - corners[:, i]
        y = corners[:, (i + 2) % 3] - corners[:, i]
        angle = np.arctan2(np.linalg.norm(np.cross(x, y), axis=1), np.sum(x * y, axis=1))
        np.add.at(accum, tri[:, i], angle[:, None] * units)
    vectors = accum[weld[skin]]
    if np.any(np.linalg.norm(vectors, axis=1) < 1e-10):
        raise ValueError("Degenerate face vertex")
    normals[skin] = _encode_octa(vectors)


def smooth_forehead_normals(data, virt, top_z=.45, face_y=-.05):
    """Average hair normals where the fit made vertices coincide on the forehead.

    Must run after fit(): the neck shift moves hair vertices by up to 6 cm, which
    creates new coincident pairs whose normals still point 10-90 degrees apart.
    """
    def pointer(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x50000000

    def u32(at):
        return struct.unpack_from("<I", data, at)[0]

    dr = pointer(pointer(48))
    model = pointer(pointer(pointer(dr + 80)))
    count = struct.unpack_from("<H", data, model + 16)[0]
    total = 0
    for i in range(count):
        material = struct.unpack_from("<H", data, pointer(model + 32) + 2 * i)[0]
        if material != 4:
            continue
        geom = pointer(pointer(model + 8) + 8 * i)
        vb = pointer(geom + 8)
        n = u32(pointer(vb + 64) + 312) >> 10
        blob = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000
        fmt = pointer(vb + 64)
        off_n = u32(fmt + 16)
        origin = np.frombuffer(data, "<f4", 3, blob + 96).copy()
        step = np.frombuffer(data, "<f4", 3, blob + 112).copy()
        w = np.frombuffer(data, "<u8", n, blob + 128).copy()
        pos = np.column_stack([((w >> 16 & 65535) << 8) | (w & 255),
                               ((w >> 32 & 65535) << 8) | (w >> 8 & 255),
                               w >> 48]) * step + origin
        words = np.frombuffer(data, "<u4", n, blob + off_n).copy()
        nrm = _decode_octa(words)
        mask = (pos[:, 2] > top_z) & (pos[:, 1] < face_y)
        if not mask.any():
            continue
        key = np.round(pos * 10000).astype(np.int64)
        _, inv = np.unique(key, axis=0, return_inverse=True)
        inv = np.asarray(inv).ravel()
        acc = np.zeros((inv.max() + 1, 3))
        cnt = np.zeros(inv.max() + 1)
        np.add.at(acc, inv[mask], nrm[mask])
        np.add.at(cnt, inv[mask], 1)
        avg = acc / np.maximum(cnt[:, None], 1)
        avg /= np.maximum(np.linalg.norm(avg, axis=1, keepdims=True), 1e-9)
        new = nrm.copy()
        new[mask] = avg[inv[mask]]
        words[mask] = _encode_octa(new[mask])
        data[blob + off_n:blob + off_n + 4 * n] = words.astype("<u4").tobytes()
        total += int(mask.sum())
    return total
