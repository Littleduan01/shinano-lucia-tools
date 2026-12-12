"""Windows player entry point. All game writes go through a recoverable journal."""
import argparse
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

REPO = Path(__file__).resolve().parents[1]
TOOLS = REPO / "tools"
PHASE = "启动"
VERSION = "v0.1.0-rc.4"
RPF_LOADER_DLL = "darner_rpf_mods.dll"


def progress(label):
    global PHASE
    PHASE = label
    print(f"\n[{label}]", flush=True)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, document):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(document, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def restore(journal, state):
    # Validate both entries before changing either. The same operation can
    # finish an interrupted installation, uninstall, or restore attempt.
    for entry in state["files"]:
        target, backup = Path(entry["target"]), Path(entry["backup"])
        current = checksum(target) if target.exists() else None
        before = entry["before"]
        if current not in (None, before, entry["after"]):
            raise ValueError(f"安装后文件已被其他程序修改，请先另存该文件：{target}")
        if backup.exists():
            if before is None or checksum(backup) != before:
                raise ValueError(f"备份校验失败：{backup}")
        elif before is not None and current != before:
            raise ValueError(f"还原所需的备份缺失：{backup}")
    state["phase"] = "restoring"
    save(journal, state)
    for entry in reversed(state["files"]):
        target, backup = Path(entry["target"]), Path(entry["backup"])
        if backup.exists():
            os.replace(backup, target)
        elif entry["before"] is None:
            target.unlink(missing_ok=True)
        Path(entry["stage"]).unlink(missing_ok=True)
        if (checksum(target) if target.exists() else None) != entry["before"]:
            raise OSError(f"还原校验失败：{target}")
    journal.unlink()


def deploy(journal, pairs):
    nonce = uuid.uuid4().hex
    state = {"version": VERSION, "phase": "installing", "files": []}
    for source, target in pairs:
        target.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(target.parent).free < source.stat().st_size:
            raise OSError(f"安装盘空间不足：{target.parent}")
        state["files"].append({
            "target": str(target), "before": checksum(target) if target.exists() else None,
            "after": checksum(source), "backup": str(target.with_name(target.name + "." + nonce + ".before")),
            "stage": str(target.with_name(target.name + "." + nonce + ".new")),
        })
    save(journal, state)
    try:
        for (source, target), entry in zip(pairs, state["files"]):
            staged = Path(entry["stage"])
            with staged.open("xb") as dst, source.open("rb") as src:
                shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
                dst.flush()
                os.fsync(dst.fileno())
            if checksum(staged) != entry["after"]:
                raise OSError(f"复制校验失败：{target}")
        for (_, target), entry in zip(pairs, state["files"]):
            if (checksum(target) if target.exists() else None) != entry["before"]:
                raise OSError(f"安装时目标档案发生变化：{target}")
            if entry["before"] is not None:
                target.rename(entry["backup"])
            os.replace(entry["stage"], target)
        state["phase"] = "installed"
        save(journal, state)
    except BaseException:
        restore(journal, state)
        raise


def folder(label, supplied, marker):
    while True:
        raw = supplied or input(f"{label}（可将文件夹拖入窗口）：").strip().strip('"')
        path = Path(raw).expanduser().resolve()
        if marker is None and path.is_dir():
            return path
        if marker and (path / marker).is_file():
            return path
        expected = marker or "所选目录"
        if supplied:
            raise ValueError(f"{label}中找不到 {expected}")
        print(f"这个位置找不到 {expected}，请重新选择。")


def larpcity_root(loader):
    if loader.name.lower() == "rpf" and loader.parent.name.lower() == "mods":
        loader = loader.parent.parent
    if loader.name.lower() == "bin" and (loader / "larp.exe").is_file():
        loader = loader.parent
    if (loader / "bin/larp.exe").is_file() and (loader / "bin/launch.ps1").is_file():
        return loader
    return None


def install_targets(args, game, loader):
    larp = larpcity_root(loader)
    plugin = None
    if larp is not None:
        config = larp / "game-dir.txt"
        if config.is_file():
            with config.open(encoding="utf-8-sig") as stream:
                configured = stream.readline().strip()
            if configured and Path(configured).resolve() != game:
                raise ValueError(f"LarpCity 配置的游戏目录是 {configured}。请选择该游戏目录，或用 configure.cmd 更新配置。")
        overlay = larp / "mods/rpf"
        if args.overlay and Path(args.overlay).resolve() != overlay.resolve():
            raise ValueError(f"LarpCity 覆盖目录应为 {overlay}")
        if not (TOOLS / RPF_LOADER_DLL).is_file():
            raise FileNotFoundError(f"工具包缺少 LarpCity 适配 DLL：{TOOLS / RPF_LOADER_DLL}")
        plugin = (larp / "mods").resolve() / RPF_LOADER_DLL
        print(f"已识别 LarpCity，将同时安装 RPF 加载 DLL 到 {plugin.parent}。")
    elif args.overlay:
        overlay = Path(args.overlay).resolve()
    elif (loader / "mods/rpf").is_dir() or (loader / "mods" / RPF_LOADER_DLL).is_file():
        overlay = loader / "mods/rpf"
    elif loader.name.lower() == "rpf" and loader.parent.name.lower() == "mods":
        overlay = loader
    elif not args.yes and input("使用该目录下的 mods/rpf？[Y/n] ").strip().lower() in ("n", "no"):
        overlay = folder("选择运行器配置中实际使用的 RPF 覆盖目录", None, None)
    else:
        overlay = loader / "mods/rpf"

    stock = game / "packs.rpf"
    rpf = overlay.resolve() / "packs.rpf"
    if rpf.resolve() == stock.resolve() or (rpf.exists() and stock.exists() and rpf.samefile(stock)):
        raise ValueError("覆盖目录与游戏原始 packs.rpf 重合，请选择运行器的 Mod 覆盖目录。")
    return rpf, plugin


def install(args, home, journal):
    from player_inputs import build_inputs
    from prepare_textures import ORIGINAL_SHA256
    game = folder("选择游戏根目录", args.game, "game_scarlett_master.exe")
    loader = folder("选择 LarpCity 或 Darner 的运行器目录（Darner 自定义布局可选 RPF 覆盖目录）", args.loader, None)
    rpf, plugin = install_targets(args, game, loader)
    model = folder("选择解压后的信浓模型目录", args.model, "FBX/Shinano.fbx")
    pngs = ["body", "costume", "face", "hair", "costume_normal", "hair_normal"]
    missing = [s for s in pngs if not (model / "PNG" / f"Shinano_{s}.png").is_file()]
    if missing:
        raise ValueError("模型包缺少 PNG：" + ", ".join(missing))
    tex = game / "data/ttdb/peds/peds_loose.ttpf"
    if not tex.is_file() or not (game / "packs.rpf").is_file():
        raise ValueError("游戏目录缺少 packs.rpf 或 peds_loose.ttpf")
    original = Path(args.original).resolve() if args.original else tex
    if checksum(original) != ORIGINAL_SHA256:
        if args.original:
            raise ValueError("选择的贴图库不是本版支持的原版文件")
        original = Path(input("游戏内贴图库已修改。请拖入单独保留的原版 peds_loose.ttpf：").strip().strip('"')).resolve()
        if checksum(original) != ORIGINAL_SHA256:
            raise ValueError("原版贴图库校验失败")
    targets = [rpf, tex] if plugin is None else [rpf, tex, plugin]
    print("将安装到\n  " + "\n  ".join(map(str, targets)) + "\n现有文件会保留备份，可用同一启动器卸载。")
    if rpf.exists():
        print("加载器已有同名覆盖包。安装期间，原覆盖包内的其他 Mod 将停用。")
    if not args.yes and input("请退出游戏和运行器。确认继续？[Y/n] ").strip().lower() not in ("", "y", "yes"):
        return
    if shutil.disk_usage(home).free < 8 * 1024**3:
        raise OSError("构建缓存盘需要至少 8 GiB 可用空间")
    with tempfile.TemporaryDirectory(prefix="build-", dir=home) as tmp:
        work = Path(tmp)
        env = {k: v for k, v in os.environ.items() if k != "SHINANO_TTPF_SRC"}
        env.update(SHINANO_WORKSPACE=str(work), GTA6_GAME_DIR=str(game),
                   VICERPF_EXE=str(TOOLS / "vicerpf.exe"), ZDD_BUILDER_EXE=str(TOOLS / "zdd_builder.exe"))
        with (home / "last-run.log").open("a", encoding="utf-8") as log:
            def run(command, **options):
                subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, **options)

            build_inputs(work, game, model, original, Path(args.blender), TOOLS, progress, run)
            progress("生成猫耳、尾巴、丝带、挂带和裙摆物理，打包并回读核对")
            output = work / "result"
            run([sys.executable, REPO / "scripts/build_single_coat.py", output, "--physics"], env=env, check=True)
        progress("安装到游戏并记录备份")
        pairs = [(output / "packs.rpf", rpf), (output / "peds_loose.ttpf", tex)]
        if plugin is not None:
            pairs.append((TOOLS / RPF_LOADER_DLL, plugin))
        deploy(journal, pairs)
    print("安装完成。请从所选运行器启动游戏，Lucia 会自动穿上信浓造型。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "uninstall"])
    parser.add_argument("--home", required=True, type=Path)
    for option in ("game", "loader", "overlay", "model", "original", "blender"):
        parser.add_argument("--" + option)
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    home = args.home.resolve()
    home.mkdir(parents=True, exist_ok=True)
    journal = home / "installation.json"
    with (home / "install.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("另一个安装或卸载任务正在运行") from None
        (home / "last-run.log").write_text(f"{VERSION} {args.action}\n", encoding="utf-8")
        (home / "last-error.json").unlink(missing_ok=True)
        if journal.exists():
            state = json.loads(journal.read_text(encoding="utf-8"))
            if state["phase"] == "installed" and args.action == "install":
                print("已有安装记录。更换模型或升级前，请先运行卸载。")
                return
            progress("恢复安装前的文件")
            restore(journal, state)
            print(f"已核对 {len(state['files'])} 处目标，安装前状态恢复完成。")
            if args.action == "uninstall":
                return
        if args.action == "install":
            install(args, home, journal)
        elif not journal.exists():
            print("当前没有需要卸载的安装记录。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
        print(f"失败阶段：{PHASE}\n原因：{error}", file=sys.stderr)
        if "--home" in sys.argv:
            home = Path(sys.argv[sys.argv.index("--home") + 1])
            if home.is_dir():
                with (home / "last-run.log").open("a", encoding="utf-8") as log:
                    print(f"失败阶段：{PHASE}\n{error}", file=log)
                save(home / "last-error.json", {"stage": PHASE, "error": str(error)})
        sys.exit(1)
