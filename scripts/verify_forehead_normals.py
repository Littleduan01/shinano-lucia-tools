"""Verify whether the forehead normals actually became consistent."""
import struct
import sys
from pathlib import Path

import numpy as np

SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("work/shinano_dress/external_native_control.zdd")
VIRT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(str(SRC) + ".virt")


def sgn(x):
    return np.where(x >= 0, 1.0, -1.0)


def decode_octa(words):
    ix = (words & 1023).astype(np.float64)
    iy = ((words >> 10) & 1023).astype(np.float64)
    ox = ix / 1023.0 * 2.0 - 1.0
    oy = iy / 1023.0 * 2.0 - 1.0
    nz = 1.0 - np.abs(ox) - np.abs(oy)
    neg = nz < 0
    if neg.any():
        nx, ny = ox.copy(), oy.copy()
        ox = np.where(neg, (1.0 - np.abs(ny)) * sgn(nx), nx)
        oy = np.where(neg, (1.0 - np.abs(nx)) * sgn(ny), ny)
    v = np.column_stack([ox, oy, nz])
    v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    return v


def main():
    d = SRC.read_bytes()
    virt = int(VIRT.read_text())

    def ptr(at):
        return struct.unpack_from("<Q", d, at)[0] - 0x50000000

    def u32(at):
        return struct.unpack_from("<I", d, at)[0]

    dr = ptr(ptr(48))
    model = ptr(ptr(ptr(dr + 80)))
    count = struct.unpack_from("<H", d, model + 16)[0]
    for i in range(count):
        mat = struct.unpack_from("<H", d, ptr(model + 32) + 2 * i)[0]
        if mat != 4:
            continue
        geom = ptr(ptr(model + 8) + 8 * i)
        vb = ptr(geom + 8)
        n = u32(ptr(vb + 64) + 312) >> 10
        blob = virt + struct.unpack_from("<Q", d, vb + 24)[0] - 0x60000000
        fmt = ptr(vb + 64)
        off_n = u32(fmt + 16)
        origin = np.frombuffer(d, "<f4", 3, blob + 96).copy()
        step = np.frombuffer(d, "<f4", 3, blob + 112).copy()
        w = np.frombuffer(d, "<u8", n, blob + 128).copy()
        pos = np.column_stack([((w >> 16 & 65535) << 8) | (w & 255),
                               ((w >> 32 & 65535) << 8) | (w >> 8 & 255),
                               w >> 48]) * step + origin
        nrm = decode_octa(np.frombuffer(d, "<u4", n, blob + off_n).copy())
        mask = (pos[:, 2] > 0.45) & (pos[:, 1] < -0.05)
        print(f"geometry {i}: {n} verts, forehead {int(mask.sum())}")
        if not mask.any():
            continue
        key = np.round(pos * 10000).astype(np.int64)
        p = pos[mask]
        nn = nrm[mask]
        k = np.round(p * 10000).astype(np.int64)
        uniq, inv, cnt = np.unique(k, axis=0, return_inverse=True, return_counts=True)
        spread = []
        for g in np.where(cnt > 1)[0]:
            sel = inv == g
            if sel.sum() < 2:
                continue
            v = nn[sel]
            spread.append(np.degrees(np.arccos(np.clip((v @ v.T).min(), -1, 1))))
        if spread:
            spread = np.array(spread)
            print(f"  duplicate groups {len(spread)}, normal spread median "
                  f"{np.median(spread):.1f}deg, >10deg {(spread > 10).mean() * 100:.1f}%")
        else:
            print("  no duplicate groups on the forehead")


if __name__ == "__main__":
    main()
