"""Build a single-variable forehead test from the fitted near-LOD Shinano ZDD."""

import argparse
import struct
from pathlib import Path

import numpy as np
from shinano_outfit_fit import _encode_octa


def probe(source, virt, geometries, mode):
    data = bytearray(source)

    def ptr(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x50000000

    def gfx(at):
        return virt + struct.unpack_from("<Q", data, at)[0] - 0x60000000

    def uint(at):
        return struct.unpack_from("<I", data, at)[0]

    model = ptr(ptr(ptr(ptr(ptr(48)) + 80)))
    materials = ptr(model + 32)
    if struct.unpack_from("<H", data, model + 16)[0] != 8 or struct.unpack_from(
        "<8H", data, materials
    ) != (1, 1, 2, 2, 2, 3, 4, 4):
        raise ValueError("Expected the fitted eight-geometry Shinano near LOD")
    for i in geometries:
        geom = ptr(ptr(model + 8) + 8 * i)
        if mode == "hide":
            iblob = gfx(ptr(ptr(geom + 64)) + 24)
            meshlets = struct.unpack_from("<H", data, iblob)[0]
            words = np.frombuffer(data, "<u4", uint(iblob + 4), iblob + 12 + 16 * meshlets)
            vertex = words & 127
            words[:] = (words & 0xFFE00000) | vertex | (vertex << 7) | (vertex << 14)
            print(f"geometry {i}: collapsed {len(words)} index triples")
        else:
            vb = ptr(geom + 8)
            fmt, blob = ptr(vb + 64), gfx(vb + 24)
            n = uint(fmt + 312) >> 10
            if uint(blob + 108) != 2:
                raise ValueError("Unsupported axis order")
            packed = np.frombuffer(data, "<u8", n, blob + 128)
            xyz = np.column_stack(
                (
                    ((packed >> 16 & 65535) << 8) | (packed & 255),
                    ((packed >> 32 & 65535) << 8) | (packed >> 8 & 255),
                    packed >> 48,
                )
            )
            xyz = xyz * np.frombuffer(data, "<f4", 3, blob + 112) + np.frombuffer(
                data, "<f4", 3, blob + 96
            )
            forehead = (xyz[:, 2] > 0.45) & (xyz[:, 1] < -0.05)
            normals = np.frombuffer(data, "<u4", n, blob + uint(fmt + 16))
            for side, direction in (
                (xyz[:, 0] < 0, [-1.0, -0.4, 0.0]),
                (xyz[:, 0] >= 0, [1.0, -0.4, 0.0]),
            ):
                mask = forehead & side
                if not mask.any():
                    raise ValueError(f"Empty normal control on geometry {i}")
                normals[mask] = _encode_octa(np.array([direction]))[0]
            print(f"geometry {i}: opposed normals on {forehead.sum()} forehead vertices")
    return data


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--virt", type=int, required=True)
    cli.add_argument("--geometry", nargs="+", choices=(5, 6, 7), type=int, required=True)
    cli.add_argument("--mode", choices=("hide", "normal"), required=True)
    args = cli.parse_args()
    data = probe(args.source.read_bytes(), args.virt, args.geometry, args.mode)
    with args.output.open("xb") as output:
        output.write(data)
