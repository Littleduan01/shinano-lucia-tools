"""Rebuild release inputs from a supported local game and Shinano FBX."""
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import zlib

import numpy as np

from prepare_textures import prepare
from shinano_motion import bone_hash

REPO = Path(__file__).resolve().parents[1]
PACKS_SHA = "ed6c55c60112704f7e551cfbb2446f7f069bfd7caa1c257bc427595cf7434651"
FBX_SHA = "ce997c4ae6f947d7267bdebd35efd0ef2f92a8476f73442f61863c8fe34dca26"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def model_order(path):
    # Blender may join separate FBX objects in different orders. Restore the
    # tested triangle groups before the builder splits them into 24k batches.
    data = bytearray(path.read_bytes())
    size = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + size])
    layout = json.loads((REPO / "examples/model_order.json").read_text())

    def accessor(index):
        a = doc["accessors"][index]
        v = doc["bufferViews"][a["bufferView"]]
        dtype = np.dtype({5123: "<u2", 5125: "<u4", 5126: "<f4"}[a["componentType"]])
        width = {"SCALAR": 1, "VEC3": 3, "VEC2": 2}[a["type"]]
        return np.ndarray((a["count"], width), dtype, data,
                          28 + size + v.get("byteOffset", 0) + a.get("byteOffset", 0),
                          (v.get("byteStride", width * dtype.itemsize), dtype.itemsize))

    for name, groups in layout.items():
        mesh = next(m for m in doc["meshes"] if m["name"] == name)
        prim, = mesh["primitives"]
        tris = accessor(prim["indices"]).reshape(-1, 3)
        attrs = prim["attributes"]
        values = np.column_stack((accessor(attrs["POSITION"]), accessor(attrs["TEXCOORD_0"])))
        anchors = {h for _, h in groups}
        starts = {}
        for index, triangle in enumerate(values[tris]):
            key = hashlib.sha256(triangle.tobytes()).hexdigest()
            if key in anchors:
                if key in starts:
                    raise ValueError(f"Duplicate triangle group in {name}")
                starts[key] = index
        if starts.keys() != anchors:
            raise ValueError(f"Unsupported FBX or Blender export order in {name}")
        order = np.concatenate([np.arange(starts[h], starts[h] + n) for n, h in groups])
        if not np.array_equal(np.sort(order), np.arange(len(tris))):
            raise ValueError(f"Incomplete triangle groups in {name}")
        tris[:] = tris[order]
    path.write_bytes(data)


def make_materials(path, template, mapping):
    data = bytearray(path.read_bytes())
    # Native five-slot ped_standard texture records. Only the three authored
    # diffuse slots use model-specific keys, the auxiliaries refer to the game.
    for material, first in enumerate((0x1B0, 0x590, 0x970, 0xD50, 0x1130)):
        for slot in range(5):
            at = first + 128 * slot
            if struct.unpack_from("<Q", data, at + 32)[0] != 6:
                raise ValueError("Unexpected near material record")
            native = 0xE20 + slot * 32
            name = struct.unpack_from("<I", template, native + 8)[0]
            key = struct.unpack_from("<Q", template, native + 24)[0]
            if slot == 0 and 1 <= material <= 3:
                label = ("shinano_body", "shinano_costume", "shinano_face")[material - 1]
                name, key = bone_hash(label), int(mapping[label], 16)
            struct.pack_into("<6Q", data, at, 6, name, 0x50000000 + at + 5, key, 0, 0)
    return data


def match_released_skin(data, virt):
    # The historical Rust builder broke equal-weight ties using hash-map
    # iteration order. Keep its accepted adjacent joint order for this FBX.
    def ptr(at):
        return struct.unpack_from("<Q", data, at)[0] - 0x50000000

    ties = json.loads((REPO / "examples/skin_ties.json").read_text())
    model = ptr(ptr(ptr(ptr(ptr(48)) + 80)))
    for geom_id, groups in ties.items():
        geom = ptr(ptr(model + 8) + 8 * int(geom_id))
        vb = ptr(geom + 8)
        fmt = ptr(vb + 64)
        base = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000
        offsets = struct.unpack_from("<2I", data, fmt + 20 * 4)
        for slot, vertices in groups.items():
            first = int(slot)
            for vertex in vertices:
                a, b = (base + offsets[j // 4] + vertex * 4 + j % 4 for j in (first, first + 1))
                data[a], data[b] = data[b], data[a]


def build_inputs(work, game, assets, original, blender, tools, progress, run=subprocess.run):
    from player_hair import collapse_inner
    if digest(game / "packs.rpf") != PACKS_SHA:
        raise ValueError("游戏 packs.rpf 与本版不匹配。请核对游戏版本和所选目录。")
    if digest(assets / "FBX/Shinano.fbx") != FBX_SHA:
        raise ValueError("此版本支持 Shinano ver1.02 AMS v0.0.12 的原始 FBX。")
    builder = tools / "zdd_builder.exe"
    sixng = tools / "sixng.exe"
    progress("从原版游戏提取 Lucia 骨架")
    lucia = work / "exports/lucia/lucia.glb"
    lucia.parent.mkdir(parents=True)
    six = [sixng, "--game", game, "--work", work / "reference", "--quiet"]
    run([*six, "index", "packs"], check=True)
    run([*six, "outfit", "player_story000_00", "-o", lucia], check=True)

    progress("在 Blender 中适配玩家的 FBX")
    env = dict(os.environ, SHINANO_WORKSPACE=str(work), SHINANO_ASSETS=str(assets))
    run([blender, "-b", "--factory-startup", "--python-exit-code", "1",
         "-P", REPO / "scripts/adapt_shinano.py"], env=env, check=True)
    glb = work / "exports/shinano/shinano_rigged.glb"
    model_order(glb)
    grid = np.zeros((49, 100))
    np.savez(glb.parent / "garment_clearance.npz", ease=grid, clearance=grid)
    progress("重建贴图库")
    textures = prepare(assets, original, work, builder, run)
    mapping = json.loads((textures / "peds_loose_inplace.ttpf.map.json").read_text())

    progress("从原包重建材质模板与毛发覆盖")
    index = json.loads((work / "reference/index/packs.json").read_text(encoding="utf-8"))
    entries = {entry["off"]: entry for entry in index["entries"]}
    templates = work / "work/zdd_inspect"
    templates.mkdir(parents=True)
    raw = work / "raw-grooms"
    raw.mkdir()
    with (game / "packs.rpf").open("rb") as archive:
        def extract(offset, target):
            entry = entries[offset]
            with target.open("xb") as output:
                for start, length, expected in entry["streams"]:
                    archive.seek(start)
                    block = zlib.decompress(archive.read(length))
                    if len(block) != expected:
                        raise ValueError(f"Unexpected resource size at {start}")
                    output.write(block)
            return entry["streams"][0][2]

        for name, offset in [("663d66951664c244", 1640845328), ("8edb7a29d80ded8d", 3320214032)]:
            extract(offset, templates / (name + ".zdd"))
        grooms = json.loads((REPO / "examples/groom_entries.json").read_text())
        for name, offset in grooms.items():
            size = extract(offset, raw / name)
            (raw / (name + ".virt")).write_text(str(size))
    loose = work / "work/shinano_mod_loose/packs.rpf/d36aafde6d1460da.rpf"
    run([builder, "--collapse-grooms", raw, loose], check=True)
    progress("生成近景网格和材质")
    out = work / "work/shinano_dress/external_native_control.zdd"
    env = {k: v for k, v in env.items() if not k.startswith("ZDD_")}
    env["ZDD_NO_TXD"] = "1"
    run([builder, glb, "player_story000_00_head_fr1_base_000_m_full", out, "1024"],
        env=env, check=True)
    data = make_materials(out, (templates / "663d66951664c244.zdd").read_bytes(), mapping)
    virt = int(out.with_suffix(".zdd.virt").read_text())
    collapse_inner(data, virt)
    match_released_skin(data, virt)
    # Blender 5.3 can round the same costume seam tangent two ways. The
    # alternate whole-file hash differs only in byte 2 of the packed tangent
    # for geometry 2 vertex 17202 and geometry 4 vertex 1334.
    if hashlib.sha256(data).hexdigest() == "81cad84d1eedf9c8af36789a6c538c69af44359a8ae755837180037db5b6d0cf":
        for offset in (0x294CEA, 0x5A64EA):
            data[offset] = 0x4C
    if hashlib.sha256(data).hexdigest() != "d77930085b0eba1155775e06503ccd657e1df57d100d75737635e8c23f01b92c":
        raise ValueError("生成的近景模型与适配版本不一致，请检查 FBX 和 Blender 版本。")
    out.write_bytes(data)
