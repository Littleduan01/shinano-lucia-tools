"""Build the four diffuse tiles and remap the existing ZDD vertex streams."""
from pathlib import Path
import struct

SIZE = 1024
TILE = SIZE // 2
GUTTER = 8
INNER = TILE - 2 * GUTTER
PARTS = ("body", "costume", "face", "hair")
COLORS = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0))


def mark_srgb(path, key):
    """Preserve the BC7 blocks and declare the painted color tiles as sRGB."""
    with path.open("r+b") as store:
        header = store.read(24)
        if header[:4] != b"RDS5":
            raise ValueError("Unknown texture store")
        n = struct.unpack_from("<I", header, 4)[0]
        index = (16 + 8 * n + 255) & ~255
        store.seek(index)
        table = store.read(16)
        if table[:4] != b"ETPF":
            raise ValueError("Missing texture index")
        count = struct.unpack_from("<I", table, 8)[0]
        store.seek(index + 16 + 16 * count)
        keys = [k for k, in struct.iter_unpack("<Q", store.read(8 * count))]
        pos = index + 16 + 16 * keys.index(key) + 4
        store.seek(pos)
        flags = struct.unpack("<I", store.read(4))[0]
        if (flags >> 3) & 127 != 98:
            raise ValueError("Expected linear BC7 donor")
        store.seek(pos)
        store.write(struct.pack("<I", (flags & ~(127 << 3)) | (99 << 3)))


def origin(material):
    return material % 2 * TILE, material // 2 * TILE


def make_atlas(png_dir, output):
    from PIL import Image

    image = Image.new("RGBA", (SIZE, SIZE))
    control = Image.new("RGB", image.size)
    for material, name in enumerate(PARTS):
        with Image.open(Path(png_dir) / f"Shinano_{name}.png") as source:
            tile = source.convert("RGBA").resize((INNER, INNER), Image.Resampling.LANCZOS)
        x, y = origin(material)
        # Stretch the boundary texels into all four sides and corners.
        padded = Image.new("RGBA", (TILE, TILE))
        padded.paste(tile, (GUTTER, GUTTER))
        for col, left in [(0, 0), (INNER - 1, TILE - GUTTER)]:
            edge = tile.crop((col, 0, col + 1, INNER)).resize((GUTTER, INNER))
            padded.paste(edge, (left, GUTTER))
        for row, top in [(GUTTER, 0), (TILE - GUTTER - 1, TILE - GUTTER)]:
            edge = padded.crop((0, row, TILE, row + 1)).resize((TILE, GUTTER))
            padded.paste(edge, (0, top))
        image.paste(padded, (x, y))
        control.paste(COLORS[material], (x, y, x + TILE, y + TILE))
    image.save(output / "Shinano_atlas.png")
    control.save(output / "uv_quadrants.png")
    return control


def remap(data, virt, control, reduced=False):
    """Read both vertex declarations and check each rewritten UV against the control."""
    def pointer(at):
        off = struct.unpack_from("<Q", data, at)[0] - 0x50000000
        if not 0 <= off < virt:
            raise ValueError(f"Invalid system pointer at {at:#x}")
        return off

    def u32(at):
        return struct.unpack_from("<I", data, at)[0]

    drawable = pointer(pointer(48))
    model = pointer(pointer(pointer(drawable + 80)))
    geometries = pointer(model + 8)
    assignments = pointer(model + 32)
    count = struct.unpack_from("<H", data, model + 16)[0]
    report = []
    for i in range(count):
        material = struct.unpack_from("<H", data, assignments + 2 * i)[0] - 1
        if not 0 <= material < len(PARTS):
            raise ValueError(f"Unknown material index on geometry {i}")
        x, y = origin(material)
        geom = pointer(geometries + 8 * i)
        vb = pointer(geom + 8)
        fmt = pointer(vb + 64)
        vertices = u32(fmt + 312) >> 10
        blob = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000
        if not virt <= blob < len(data) or vertices == 0:
            raise ValueError("Invalid vertex buffer")
        for stream in (0, 1):
            offset = u32(fmt + (28 + stream) * 4)
            packed = u32(blob + (3 + stream) * 4)
            if packed & 255 != 0x28 or (packed >> 8) * 2 != offset:
                raise ValueError("Inconsistent UV stream declarations")
            start = blob + offset
            for j in range(vertices):
                at = start + 4 * j
                u, v = struct.unpack_from("<hh", data, at)
                if not (0 <= u <= 8192 and 0 <= v <= 8192):
                    raise ValueError(f"UV would wrap on geometry {i}, vertex {j}")
                a = round((x + GUTTER + INNER * u / 8192) * 8192 / SIZE)
                b = round((y + GUTTER + INNER * v / 8192) * 8192 / SIZE)
                struct.pack_into("<hh", data, at, a, b)
                a, b = struct.unpack_from("<hh", data, at)
                if control.getpixel((a * SIZE // 8192, b * SIZE // 8192)) != COLORS[material]:
                    raise ValueError(f"Wrong atlas tile on geometry {i}")
        report.append({"geometry": i, "material": PARTS[material], "vertices": vertices})
    if {row["material"] for row in report} != set(PARTS):
        raise ValueError("Missing Shinano material")
    if not reduced and [r["material"] for r in report] != ["body"] * 2 + ["costume"] * 3 + ["face"] + ["hair"] * 2:
        raise ValueError("Unexpected Shinano geometry layout")
    return report
