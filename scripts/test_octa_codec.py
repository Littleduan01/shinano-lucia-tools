"""Round-trip the octahedral normal codec used by the hair scripts."""
import numpy as np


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


def encode_octa(n):
    v = n / np.maximum(np.abs(n).sum(1, keepdims=True), 1e-12)
    nx, ny, nz = v[:, 0], v[:, 1], v[:, 2]
    neg = nz < 0
    ox = np.where(neg, (1.0 - np.abs(ny)) * sgn(nx), nx)
    oy = np.where(neg, (1.0 - np.abs(nx)) * sgn(ny), ny)
    ix = np.clip(np.rint((ox * 0.5 + 0.5) * 1023), 0, 1023).astype(np.uint32)
    iy = np.clip(np.rint((oy * 0.5 + 0.5) * 1023), 0, 1023).astype(np.uint32)
    return np.uint32(1 << 31) | np.uint32(512 << 20) | (iy << 10) | ix


rng = np.random.default_rng(0)
n = rng.normal(size=(2000, 3))
n /= np.linalg.norm(n, axis=1, keepdims=True)
w = encode_octa(n)
back = decode_octa(w)
ang = np.degrees(np.arccos(np.clip((n * back).sum(1), -1, 1)))
print(f"round-trip error: mean {ang.mean():.3f}deg max {ang.max():.3f}deg")
print("sample words:", [hex(int(x)) for x in w[:5]])
print("decoded y:", np.round(back[:5, 1], 3), " original y:", np.round(n[:5, 1], 3))

# 检查编码后的高位结构
print("bit31 set:", ((w >> 31) & 1).all())
print("mid field unique:", np.unique((w >> 20) & 1023))
