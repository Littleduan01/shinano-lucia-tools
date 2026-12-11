"""Lucia-only head identity deltas and hidden original eye/brow/lash meshes."""
from pathlib import Path
import struct

PARTS = Path("packs.rpf/cd7a054a02ce9125.rpf")
DELTAS = ("1304094779782622", "16166cda7f6f0b79", "aa7aa61f93a8e7e1", "eb90fea3c5ce07d8")


def pointer(data, at):
    return struct.unpack_from("<Q", data, at)[0] - 0x50000000


def identity_deltas(game, read_entry):
    """Collapse the full original head, including the neck seam, in Lucia's four private morphs."""
    sizes = (8983, 2958, 1680, 599)
    base_heads = (("f57ab0a24347706e", 3200), ("cabdb7bff241a3ec", 4208), ("e6fc492bb0286521", 3056))
    result = {}
    for stem, virt in base_heads:
        base = read_entry(game / "packs.rpf/b8d65e5e2347505a.rpf" / (stem + ".zdd"))
        dr = pointer(base, pointer(base, 48))
        for level in range(4):
            lod = pointer(base, dr + 80 + 8 * level)
            if lod < 0:
                continue
            model = pointer(base, pointer(base, lod))
            geom = pointer(base, pointer(base, model + 8))
            vb = pointer(base, geom + 8)
            fmt = pointer(base, vb + 64)
            count = struct.unpack_from("<I", base, fmt + 312)[0] >> 10
            rel = PARTS / DELTAS[sizes.index(count)]
            blob = virt + struct.unpack_from("<Q", base, vb + 24)[0] - 0x60000000
            joint_stream = struct.unpack_from("<I", base, blob + 32)[0]
            if joint_stream & 255 != 0x8C:
                raise ValueError("Unexpected head vertex format")
            table = blob + (joint_stream >> 8) * 2
            # Upper half of the third joint word: one-based morph index for this vertex.
            indices = [struct.unpack_from("<H", base, table + 16 * i + 10)[0] - 1 for i in range(count)]
            if sorted(indices) != list(range(count)) or rel in result:
                raise ValueError("Expected a unique, complete Lucia morph permutation")
            origin = struct.unpack_from("<3f", base, blob + 96)
            step = struct.unpack_from("<3f", base, blob + 112)
            mode = struct.unpack_from("<I", base, blob + 108)[0]
            order = {0: (2, 1, 0), 1: (1, 2, 0), 2: (0, 1, 2)}[mode]
            deltas = [None] * count
            for i, morph in enumerate(indices):
                w = struct.unpack_from("<Q", base, blob + 128 + 8 * i)[0]
                xyz = (((w >> 16 & 65535) << 8) | (w & 255),
                       ((w >> 32 & 65535) << 8) | (w >> 8 & 255), w >> 48)
                point = [origin[a] + xyz[a] * step[a] for a in order]
                deltas[morph] = tuple((c - v) * 0.995 for c, v in zip((0, -0.05, 0.63), point))
            raw = bytearray(read_entry(game / rel))
            if pointer(raw, 16) != 112 or len(raw) < 272 + 8 * count:
                raise ValueError("Expected a head morph, not its same-name drawable")
            axes = list(zip(*deltas))
            struct.pack_into("<3f", raw, 244, *(min(a) for a in axes))
            low = struct.unpack_from("<3f", raw, 244)
            limits = (16777215, 16777215, 65535)
            struct.pack_into("<3f", raw, 256, *((max(a) - l) / m for a, l, m in zip(axes, low, limits)))
            stride = struct.unpack_from("<3f", raw, 256)
            for i, vec in enumerate(deltas):
                x, y, z = [min(m, max(0, round((v - l) / d))) for v, l, d, m in zip(vec, low, stride, limits)]
                word = (z << 48) | ((y >> 8) << 32) | ((x >> 8) << 16) | ((y & 255) << 8) | (x & 255)
                struct.pack_into("<Q", raw, 272 + 8 * i, word)
            result[rel] = raw
    if len(result) != len(sizes):
        raise ValueError("Missing Lucia head LOD")
    return result


def hidden_triangles(raw, virt):
    """Make each triangle use one vertex. Preserve buffers used by skinning."""
    data = bytearray(raw)
    def count(at):
        return struct.unpack_from("<H", data, at)[0]
    def ptr(at):
        return pointer(data, at)
    visited = set()
    for i in range(count(40)):
        drawable = ptr(ptr(48) + 8 * i)
        for lod in range(4):
            models = ptr(drawable + 80 + 8 * lod)
            if models < 0:
                continue
            for j in range(count(models + 8)):
                model = ptr(ptr(models) + 8 * j)
                for k in range(count(model + 16)):
                    geom = ptr(ptr(model + 8) + 8 * k)
                    ib = ptr(ptr(geom + 64))
                    offset = virt + struct.unpack_from("<Q", data, ib + 24)[0] - 0x60000000
                    if offset in visited:
                        continue
                    visited.add(offset)
                    meshlets = count(offset)
                    triangles = struct.unpack_from("<I", data, offset + 4)[0]
                    start = offset + 12 + 16 * meshlets
                    if not virt <= offset < start <= start + 4 * triangles <= len(data):
                        raise ValueError("Invalid face index buffer")
                    for at in range(start, start + 4 * triangles, 4):
                        word = struct.unpack_from("<I", data, at)[0]
                        vertex = word & 127
                        if word >> 21 >= meshlets:
                            raise ValueError("Invalid facial meshlet index")
                        struct.pack_into("<I", data, at, (word & 0xFFE00000) | vertex * 0x4081)
    if raw == data:
        raise ValueError("No facial triangles hidden")
    return data


def assets(root, game, read_entry):
    import json
    changes = identity_deltas(game, read_entry)
    sizes = {Path(str(rel) + ".virt"): b"240" for rel in changes}
    index = root / "work/fr1_all_lods.json"
    if index.is_file():
        manifest = json.loads(index.read_text(encoding="utf-8"))
    else:
        index = Path(__file__).resolve().parents[1] / "examples/lucia_eye_entries.json"
        manifest = json.loads(index.read_text(encoding="utf-8"))
    names = {"player_story000_00_" + suffix for suffix in (
        "head_fr1_lat_000_m_eyes", "head_fr1_lat_000_m_eyecap",
        "browsangle_fr1_000_medium_n_full", "lashesnatural_fr1_000_full")}
    for path, item in manifest.items():
        if item["name"] not in names:
            continue
        rel = Path(path)
        changes[rel] = hidden_triangles(read_entry(game / rel), item["virtual"])
        sizes[Path(str(rel) + ".virt")] = str(item["virtual"]).encode()
    if len(changes) != 11:
        raise ValueError("Unexpected number of Lucia identity and eye assets")
    return changes, sizes


def fit_shinano_head(data, virt):
    """Place the face in front of the original dental rig, along with its hair."""
    offset_y = -0.063
    dr = pointer(data, pointer(data, 48))
    model = pointer(data, pointer(data, pointer(data, dr + 80)))
    boxes = pointer(data, model + 24)
    count = struct.unpack_from("<H", data, model + 16)[0]
    for i in range(count):
        material = struct.unpack_from("<H", data, pointer(data, model + 32) + 2 * i)[0]
        if material not in (3, 4):
            continue
        geom = pointer(data, pointer(data, model + 8) + 8 * i)
        vb = pointer(data, geom + 8)
        blob = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000
        if struct.unpack_from("<I", data, blob + 108)[0] != 2:
            raise ValueError("Unsupported fitted mesh axis order")
        for field in (blob + 100, boxes + 32 * (i + 1) + 4, boxes + 32 * (i + 1) + 20):
            value = struct.unpack_from("<f", data, field)[0]
            struct.pack_into("<f", data, field, value + offset_y)
        ib = pointer(data, pointer(data, geom + 64))
        start = virt + struct.unpack_from("<Q", data, ib + 24)[0] - 0x60000000
        for meshlet in range(struct.unpack_from("<H", data, start)[0]):
            field = start + 20 + 16 * meshlet
            word = struct.unpack_from("<I", data, field)[0]
            y = (word >> 12) & 4095
            struct.pack_into("<I", data, field, (word & ~0xFFF000) | (max(0, y - 1) << 12))
    for field, extreme in ((0, min), (16, max)):
        corners = [struct.unpack_from("<3f", data, boxes + (i + 1) * 32 + field) for i in range(count)]
        bounds = [extreme(axis) for axis in zip(*corners)]
        struct.pack_into("<3f", data, boxes + field, *bounds)
        bounds[2] += 1
        struct.pack_into("<3f", data, dr + 48 + field, *bounds)
