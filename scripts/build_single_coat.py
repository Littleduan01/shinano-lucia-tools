"""Build the single Lucia clothing replacement against the original packs.rpf.

The default build produces the UV-remapped RPF and its matching peds_loose.ttpf
(requires Pillow and NumPy). The --coat-only mode reproduces the earlier single-texture
experiment with the existing injected peds_loose.ttpf.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile


REPO = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("SHINANO_WORKSPACE", REPO)).resolve()
GAME = Path(os.environ.get("GTA6_GAME_DIR", ROOT / "game")).resolve()
VICERPF = Path(os.environ.get("VICERPF_EXE", REPO / "tools/vicerpf/target/release/vicerpf.exe"))
BUILDER = Path(os.environ.get("ZDD_BUILDER_EXE", REPO / "builder/target/release/zdd_builder.exe"))
GARMENT = 0xD6470473FA1C966D
ORIGINAL_ALBEDO = 0x2E67967223889F9D
CATALOG = Path("packs.rpf/f06b207fe115dd02.zmt")
ALBEDOS = Path("packs.rpf/3f22e3e5c26e8ada.zmt")
DRAWABLE = Path("packs.rpf/93159f61256ff5ae.rpf/8ea3c5eddee0a20f.zdd")


def read_entry(path):
    return subprocess.check_output([VICERPF, "--exe", GAME / "game_scarlett_master.exe", "cat", path])


def finish_pso(data):
    # Same CHKS format and signed-byte hash as tools/vicerpf/src/pso.rs.
    if data[-20:-12] != b"CHKS\0\0\0\x14":
        raise ValueError("Missing final PSO checksum section")
    data[-12:-4] = bytes(8)
    h = 0x3FAC7125
    for byte in memoryview(data).cast("b"):
        h = ((h + byte) * 1025) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h * 9) & 0xFFFFFFFF
    h = ((h ^ (h >> 11)) * 32769) & 0xFFFFFFFF
    struct.pack_into(">II", data, len(data) - 12, len(data), h)
    return data


def hide_lucia_body(data):
    """Hide the original upper, lower and first-person skin for Lucia's outfit."""
    hidden_poly = 0x1A49A1C5BB7DA0A2
    # Match the drawable AND the skin variant. The nude mesh GUIDs alone
    # are shared by female NPCs with other appearances.
    for drawable, albedo in [(0x78189D0486205147, 0x61210A63220F6879),
                              (0xBF56412FD11C384A, 0x9138399AD1C3EE70),  # kit 343c3d48, phone hands
                              (0x974FAD244FBACAD2, 0x684784BDAAF9DD3C)]:
        state = struct.pack("<QQ", drawable, albedo)
        if data.count(state) != 1:
            raise ValueError("Expected one matching Lucia body skin state")
        struct.pack_into("<Q", data, data.index(state), hidden_poly)


def hide_lucia_skirt(data):
    """Point the original tube-skirt states at the game's hidden-poly drawable.

    The three states share one drawable GUID, so they cannot be told apart by a
    drawable+albedo pair the way the body skins can. They are rewritten as a
    group; every outfit that references this kit loses the skirt.
    """
    skirt = 0x04D1E5D618863ECA
    hidden_poly = 0x1A49A1C5BB7DA0A2
    needle = struct.pack("<Q", skirt)
    hits = []
    start = 0
    while True:
        at = data.find(needle, start)
        if at < 0:
            break
        hits.append(at)
        start = at + 1
    if len(hits) != 3:
        raise ValueError(f"Expected 3 tube-skirt states, found {len(hits)}")
    for at in hits:
        struct.pack_into("<Q", data, at, hidden_poly)


def hide_lucia_shoes(data):
    """Hide the original flip-flops and Lucia's separate toenail mesh.

    The feet mesh is hidden with the lower body kit already; the flip-flops are
    a separate shoe drawable and still poke through Shinano's boots when crouching.
    """
    hidden_poly = 0x1A49A1C5BB7DA0A2
    toenails = 0x89C2D3DC53C0CAA4
    # The saved nail colour can override the default inherited from 3caedf7a.
    # Match Lucia's two albedos to preserve the other kit using the same mesh.
    states = (
        ("flip-flop", struct.pack("<Q", 0x2084E181FF70873B), 3),
        ("default toenail", struct.pack("<QQ", toenails, 0x98F0655F16B2064C), 1),
        ("tinted toenail", struct.pack("<QQ", toenails, 0x63B78433E17F9AF5), 3),
    )
    hits = []
    for name, needle, expected in states:
        count = data.count(needle)
        if count != expected:
            raise ValueError(f"Expected {expected} {name} states, found {count}")
        start = 0
        for _ in range(count):
            at = data.index(needle, start)
            hits.append(at)
            start = at + len(needle)
    for at in hits:
        struct.pack_into("<Q", data, at, hidden_poly)


def patch_wardrobe(key, painted=False, hide_body=False, hide_skirt=False, hide_shoes=False,
                   flat_normal=False, auto_outfit=False):
    data = bytearray(read_entry(GAME / CATALOG))
    if auto_outfit:
        from lucia_outfit import select_shinano_outfit
        select_shinano_outfit(data)
    # Only the three states of kit 8d4439dd, with its own normal and material.
    # The original normal map belongs to the bikini UV layout; after the atlas
    # remap it samples unrelated pixels, so the flat normal is the diagnostic
    # replacement until a matching normal atlas exists.
    normal = 0x01620F5ED02994DF if flat_normal else 0x8B66D565D9D65E47
    fields = (GARMENT, ORIGINAL_ALBEDO, 0x8B66D565D9D65E47, 0xDD22A277199C194D)
    before = struct.pack("<4Q", *fields)
    after = struct.pack("<4Q", GARMENT, key, normal, fields[3])
    if data.count(before) != 3:
        raise ValueError("Unexpected number of matching bikini wardrobe states")
    data = data.replace(before, after)
    if painted:
        kit = struct.pack("<II", 0x8D4439DD, 0xBF796DCB)
        if data.count(kit) != 1:
            raise ValueError("Could not identify the clothing tint record")
        at = data.index(kit)
        if data[at + 28:at + 35] != struct.pack("<I3B", 2814957792, 0, 0, 0):
            raise ValueError("Unexpected source palette or tint rows")
        struct.pack_into("<I3B", data, at + 28, 0, 255, 255, 255)
    if hide_body:
        hide_lucia_body(data)
    if hide_skirt:
        hide_lucia_skirt(data)
    if hide_shoes:
        hide_lucia_shoes(data)
    return finish_pso(data)


def register_albedo(key):
    data = bytearray(read_entry(GAME / ALBEDOS))
    # The root is the last 80-byte block of PSIN on this build. Its second
    # map is a table of 16 control bytes and 16 96-byte entries per group.
    root = struct.unpack_from(">I", data, 4)[0] - 80
    groups, count, block = struct.unpack_from("<IIQ", data, root + 16)
    if (groups, count, block) != (32, 410, 1):
        raise ValueError("Unknown albedo catalog layout")

    def lookup(guid):
        for step in range(groups):
            group = ((guid >> 7) + step) % groups
            base = 128 + group * 1552
            for index, marker in enumerate(data[base:base + 16]):
                entry = base + 16 + index * 96
                if marker == 128:
                    return False, base + index, entry
                if marker == (guid & 127) and struct.unpack_from("<Q", data, entry)[0] == guid:
                    return True, base + index, entry
        raise ValueError("Full albedo catalog")

    native = {}
    for group in range(groups):
        base = 128 + group * 1552
        for index, marker in enumerate(data[base:base + 16]):
            if marker < 128:
                entry = base + 16 + index * 96
                guid = struct.unpack_from("<Q", data, entry)[0]
                native[guid] = entry
    if len(native) != count or any(lookup(k)[2] != p for k, p in native.items()):
        raise ValueError("Albedo catalog probe order differs from the original")
    exists, control, entry = lookup(key)
    if exists or any(data[entry:entry + 96]):
        raise ValueError("New albedo needs an empty catalog slot")
    src = native[ORIGINAL_ALBEDO]
    data[entry:entry + 96] = data[src:src + 96]
    struct.pack_into("<Q", data, entry, key)
    struct.pack_into("<Q", data, entry + 32, key)
    data[control] = key & 127
    struct.pack_into("<I", data, root + 20, count + 1)
    if not lookup(key)[0]:
        raise ValueError("New albedo does not resolve")
    return finish_pso(data)


def member(data):
    def pointer(at):
        offset = struct.unpack_from("<Q", data, at)[0] - 0x50000000
        if not 0 <= offset < len(data):
            raise ValueError("Invalid drawable system pointer")
        return offset
    return pointer(32), pointer(pointer(pointer(48)) + 168)


def texture_plan():
    prepared = ROOT / "work/ttpf_out/ttpf_plan.json"
    return prepared if prepared.is_file() else ROOT / "work/ttpf_plan.json"


def texture_store():
    return Path(os.environ.get("SHINANO_TTPF_SRC", ROOT / "work/ttpf_out/peds_loose_inplace.ttpf"))


def check_inputs(atlas, lod_models, hide_head, restore_near_motion=True, physics=False):
    required = [GAME / "game_scarlett_master.exe", GAME / "packs.rpf", VICERPF,
                ROOT / "work/ttpf_out/peds_loose_inplace.ttpf.map.json",
                ROOT / "work/shinano_dress/external_native_control.zdd",
                ROOT / "work/shinano_dress/external_native_control.zdd.virt"]
    problems = []
    if physics:
        if not (atlas and hide_head and restore_near_motion) or lod_models is not None:
            problems.append("--physics 需要默认近景图集、头部与手脸绑定，不能与 --lod-models 同用")
        required.extend(ROOT / "exports/shinano" / name for name in (
            "accessories.json", "garment.json", "shinano_adapt_report.json"))
        try:
            import secondary_motion
        except ImportError as error:
            problems.append(f"{error}（安装 requirements.txt）")
    loose = ROOT / "work/shinano_mod_loose/packs.rpf"
    if not any(path.is_file() and path.suffix != ".virt" for path in loose.rglob("*")):
        problems.append(f"缺少已准备的松散资源树：{loose}")
    if atlas:
        plan = texture_plan()
        required.extend([BUILDER, plan, texture_store(), ROOT / "exports/shinano/shinano_rigged.glb"])
        try:
            from PIL import Image
        except ImportError as error:
            problems.append(f"{error}（安装 requirements.txt）")
        if plan.is_file():
            try:
                from shinano_atlas import PARTS
                png_dir = Path(json.loads(plan.read_text(encoding="utf-8"))["png_dir"])
                required.extend(png_dir / f"Shinano_{part}.png" for part in PARTS)
            except (ValueError, TypeError, KeyError, OSError) as error:
                problems.append(f"{plan}: {error}")
    if atlas and hide_head and restore_near_motion:
        required.append(ROOT / "exports/shinano/hand_bind_pivots.json")
    if hide_head:
        required.append(ROOT / "exports/shinano/garment_clearance.npz")
        try:
            import numpy
        except ImportError as error:
            problems.append(f"{error}（安装 requirements.txt）")
    if lod_models is not None:
        for level in ("middle", "low"):
            required.extend([lod_models / f"{level}.zdd", lod_models / f"{level}.zdd.virt"])
    problems.extend(str(path) for path in required if not path.is_file())
    if problems:
        raise ValueError("构建输入检查失败，见 docs/INSTALL.md：\n" + "\n".join(problems))


def build(output, atlas=True, lod_models=None, hide_head=True, hide_body=True,
          hide_skirt=True, hide_shoes=True, flat_normal=False, restore_near_motion=True, auto_outfit=True,
          physics=False):
    check_inputs(atlas, lod_models, hide_head, restore_near_motion, physics)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Choose an empty output directory: {output}")
    output.mkdir(parents=True, exist_ok=True)
    if (output / "packs.rpf").exists():
        raise FileExistsError(output / "packs.rpf")
    key_map = json.loads((ROOT / "work/ttpf_out/peds_loose_inplace.ttpf.map.json").read_text())
    key = int(key_map["shinano_costume"], 16)
    model = ROOT / "work/shinano_dress/external_native_control.zdd"
    data = bytearray(model.read_bytes())
    virt = int(model.with_suffix(".zdd.virt").read_text())
    bind_offsets = None
    if atlas and hide_head and restore_near_motion:
        from shinano_motion import restore_motion
        virt, bind_offsets = restore_motion(data, virt, ROOT / "exports/shinano")
    # Keep the measured material identifiers, including the coat's 3e4ccd12.
    def ptr(offset):
        return struct.unpack_from("<Q", data, offset)[0] - 0x50000000

    drawable = ptr(ptr(48))
    group = ptr(drawable + 16)
    shaders = ptr(group + 16)
    for i in range(1, 5):
        shader = ptr(shaders + 8 * i)
        cb = ptr(ptr(shader + 8))
        if struct.unpack_from("<I", data, cb)[0] != 0x3E4CCCCD:
            raise ValueError("Unexpected source shader constant")
        struct.pack_into("<I", data, cb, 0x3E4CCD10 + i)
        if i == 3 and atlas and hide_head:
            # The wardrobe normal map has a bikini seam across the face UVs.
            # Suppress that sample on the face draw, retaining the mesh normals.
            table = ptr(shader + 32)
            params = dict(struct.iter_unpack("<II", data[table + 8:table + 8 + 8 * data[table + 4]]))
            if (struct.unpack_from("<I", data, shader)[0] != 0x7574B09B
                    or params.get(0xF6712B81) != 0x404C03    # bumpiness: one float at +0x4c
                    or struct.unpack_from("<f", data, cb + 0x4C)[0] != 1.0):
                raise ValueError("Unexpected ped_standard face material")
            struct.pack_into("<f", data, cb + 0x4C, 0.0)
    ref = read_entry(GAME / DRAWABLE)
    dest_key, dest_name = member(data)
    src_key, src_name = member(ref)
    name = ref[src_name:ref.index(0, src_name)]
    old_length = data.index(0, dest_name) - dest_name
    if len(name) > old_length:
        raise ValueError("Source member name field is too short")
    data[dest_key:dest_key + 4] = ref[src_key:src_key + 4]
    data[dest_name:dest_name + old_length] = name.ljust(old_length, b"\0")
    if atlas:
        from shinano_atlas import make_atlas, mark_srgb, remap
        source_plan = json.loads(texture_plan().read_text(encoding="utf-8"))
        control = make_atlas(source_plan["png_dir"], output)
        report = remap(data, virt, control)
        (output / "uv_check.json").write_text(json.dumps(report, indent=2))
        plan = {"png_dir": str(output), "items": [
            {"name": "shinano_costume", "png": "Shinano_atlas.png", "donor": f"{key:016x}"},
        ]}
        plan_path = output / "atlas_plan.json"
        plan_path.write_text(json.dumps(plan, indent=2))
        subprocess.run([BUILDER, "--ttpf-put", texture_store(),
                        output / "peds_loose.ttpf", plan_path], check=True)
        mark_srgb(output / "peds_loose.ttpf", key)
    changes = {DRAWABLE: data, CATALOG: patch_wardrobe(key, painted=atlas, hide_body=hide_body,
                                                      hide_skirt=hide_skirt, hide_shoes=hide_shoes,
                                                      flat_normal=flat_normal, auto_outfit=atlas and auto_outfit),
               ALBEDOS: register_albedo(key)}
    sizes = {DRAWABLE.with_suffix(".zdd.virt"): str(virt).encode()}
    import lucia_head
    head_changes, head_sizes = {}, {}
    if hide_head:
        from shinano_outfit_fit import fit, smooth_forehead_normals
        lucia_head.fit_shinano_head(data, int(sizes[DRAWABLE.with_suffix(".zdd.virt")]))
        fit(data, virt, bind_offsets, smooth_near_face=True)
        smooth_forehead_normals(data, int(sizes[DRAWABLE.with_suffix(".zdd.virt")]))
        head_changes, head_sizes = lucia_head.assets(ROOT, GAME, read_entry)
        changes.update(head_changes)
        sizes.update(head_sizes)
    if atlas:
        from shinano_hair_batch import repair_hair_batches
        repair_hair_batches(data, int(sizes[DRAWABLE.with_suffix(".zdd.virt")]),
                            ROOT / "exports/shinano/shinano_rigged.glb")
    if physics:
        import secondary_motion as motion
        model, page, cloth, report = motion.build(
            data, virt, ROOT / "exports/shinano",
            read_entry(GAME / motion.CLOTH), read_entry(GAME / motion.REF))
        changes.update({DRAWABLE: model, motion.CLOTH: cloth})
        sizes[DRAWABLE.with_suffix(".zdd.virt")] = str(page).encode()
        sizes[motion.CLOTH.with_suffix(".virt")] = str(len(cloth)).encode()
        print("Secondary motion:", json.dumps(report), flush=True)
        (output / "physics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if lod_models is not None:
        if not atlas:
            raise ValueError("Reduced atlas LODs require --atlas")
        from shinano_lods import add_second_lod, drawable, prepare
        middle_sys, middle_gfx, middle_report = prepare(lod_models / "middle.zdd", data, control, 0x3E4CCD20)
        low_sys, low_gfx, low_report = prepare(lod_models / "low.zdd", data, control, 0x3E4CCD30)
        if hide_head:
            for system, graphics in [(middle_sys, middle_gfx), (low_sys, low_gfx)]:
                fitted = system + graphics
                lucia_head.fit_shinano_head(fitted, len(system))
                fit(fitted, len(system))
                graphics[:] = fitted[len(system):]
                system[:] = fitted[:len(system)]
        add_second_lod(middle_sys, middle_gfx, low_sys, low_gfx)
        for name, system, graphics in [("d6470473fa1c966d", middle_sys, middle_gfx),
                                       ("bfabbff9323055e1", low_sys, low_gfx)]:
            rel = DRAWABLE.with_name(name + ".zdd")
            native = read_entry(GAME / rel)
            src, dst = drawable(native), drawable(system)
            system[dst + 112:dst + 136] = native[src + 112:src + 136]
            changes[rel] = system + graphics
            sizes[rel.with_suffix(".zdd.virt")] = str(len(system)).encode()
        (output / "lod_uv_check.json").write_text(json.dumps(
            {"middle": middle_report, "low": low_report}, indent=2))
    with tempfile.TemporaryDirectory(dir=output) as temp:
        loose = Path(temp)
        # Carry forward the existing independent non-drawable replacements.
        original = ROOT / "work/shinano_mod_loose"
        for path in original.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(original)
            if rel in changes or rel in sizes:
                continue
            if rel.parent == lucia_head.PARTS and rel.name.removesuffix(".virt") in lucia_head.DELTAS:
                continue
            if path.parent.name == "cd7a054a02ce9125.rpf" and path.name.endswith((".zdd", ".zdd.virt")):
                continue
            target = loose / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        for rel, payload in changes.items():
            target = loose / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                f.write(payload)
        for rel, payload in sizes.items():
            (loose / rel).write_bytes(payload)
        subprocess.run([VICERPF, "mod", "pack", GAME, loose, "--out", output], check=True)
    for rel, payload in changes.items():
        if read_entry(output / rel) != payload:
            raise ValueError(f"Packed entry differs from source: {rel}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("output", type=Path, nargs="?")
    ap.add_argument("--check-inputs", action="store_true", help="检查当前模式的依赖和文件，不生成安装包")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--atlas", dest="atlas", action="store_true", help="Build the four-part diffuse atlas (default)")
    mode.add_argument("--coat-only", dest="atlas", action="store_false", help="Rebuild the previous coat-only version")
    ap.set_defaults(atlas=True)
    ap.add_argument("--lod-models", type=Path, help="Include reduced middle.zdd and low.zdd from zdd_builder")
    ap.add_argument("--keep-lucia-head", action="store_true", help="Leave the original player head visible")
    ap.add_argument("--keep-lucia-body", action="store_true", help="Keep the original upper, lower and first-person hand skin kits")
    ap.add_argument("--keep-lucia-skirt", action="store_true", help="Keep the original tube skirt visible")
    ap.add_argument("--keep-lucia-shoes", action="store_true", help="Keep the original flip-flops visible")
    ap.add_argument("--flat-normal", action="store_true", help="Diagnostic: use a flat normal map instead of the bikini normal")
    ap.add_argument("--legacy-skin", action="store_true", help="Reproduce the previous near-LOD facial and hand binding")
    ap.add_argument("--manual-outfit", action="store_true", help="Reproduce the earlier manual-outfit version")
    ap.add_argument("--physics", action="store_true", help="Build native near-LOD physics (enabled by the player installer)")
    args = ap.parse_args()
    if args.check_inputs:
        try:
            check_inputs(args.atlas, args.lod_models, not args.keep_lucia_head and args.atlas,
                         not args.legacy_skin, args.physics)
        except ValueError as error:
            ap.exit(1, f"{error}\n")
        ap.exit(0, "构建输入检查通过。\n")
    if args.output is None:
        ap.error("请提供输出目录，或使用 --check-inputs")
    build(args.output.resolve(), args.atlas, args.lod_models,
          not args.keep_lucia_head and args.atlas, not args.keep_lucia_body and args.atlas,
          not args.keep_lucia_skirt and args.atlas, not args.keep_lucia_shoes and args.atlas,
          args.flat_normal, not args.legacy_skin, not args.manual_outfit, args.physics)
