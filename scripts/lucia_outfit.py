"""Select the tested Shinano clothing combination for Lucia's story outfits."""
import hashlib
import json
from pathlib import Path
import struct


def select_shinano_outfit(catalog):
    # IDs in the mask are exclusive to player_story000_00 on this game build.
    # Check the unmodified catalog before using its record layout or identifiers.
    if hashlib.sha256(catalog).hexdigest() != "f0c954f4b1ba5a59b90bfbdba4ab1cbc900955f78deb3d57b3308d33d67c1217":
        raise ValueError("Unsupported wardrobe catalog for automatic outfit selection")
    manifest = Path(__file__).resolve().parents[1] / "examples/lucia_outfits.json"
    outfit_ids = {int(value, 16) for value in json.loads(manifest.read_text(encoding="utf-8"))}
    target_id = 0x1C80F8A8
    if len(outfit_ids) != 271 or target_id not in outfit_ids:
        raise ValueError("Incomplete Lucia outfit selection")

    cursor = 8
    blocks = []
    while catalog[cursor + 8:cursor + 16] == b"\xaa" * 8:
        blocks.append(struct.unpack_from("<II", catalog, cursor))
        cursor += 16

    selections = {}
    regions = []
    for kind, size in blocks:
        cursor = (cursor + 15) & ~15
        regions.append((kind, cursor, size))
        if kind == 0xA9D57751:  # Each 80-byte variation owns a component list at +56.
            for record in range(cursor, cursor + size, 80):
                outfit_id, = struct.unpack_from("<I", catalog, record)
                if outfit_id in outfit_ids:
                    selections[outfit_id] = record + 56
        cursor += size
    if selections.keys() != outfit_ids:
        raise ValueError("One or more Lucia outfit records could not be found")

    source = selections[target_id]
    count, capacity, ref = struct.unpack_from("<IIQ", catalog, source)
    kind, block, size = regions[(ref & 4095) - 1]
    offset = ref >> 20
    if (count, capacity, kind) != (11, 11, 0x67E54CB2) or offset + count * 8 > size:
        raise ValueError("Unexpected component array for Lucia's selected outfit")
    # On the supported catalog this eleven-item list belongs only to the target.
    # Keep the original item states and order, omitting its sunglasses accessory.
    start = block + offset
    end = start + count * 8
    components = list(struct.iter_unpack("<II", catalog[start:end]))
    shades = (0xD4ABD12B, 0x44E21C90)
    if components.count(shades) != 1 or (0x35264519, 0x44E21C90) not in components:
        raise ValueError("Target glasses or Shinano garment could not be identified")
    components.remove(shades)
    catalog[start:end] = b"".join(struct.pack("<II", *item) for item in components) + bytes(8)
    clothing = struct.pack("<IIQ", len(components), len(components), ref)
    for start in selections.values():
        catalog[start:start + 16] = clothing
