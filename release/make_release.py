"""Build a Windows player kit and its single-file launcher (maintainer command)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

REPO = Path(__file__).resolve().parents[1]
VERSION = "v0.1.0-rc.4"
RPF_LOADER = "darner_rpf_mods"
SIXNG = "4b53554e128e8984165991f4045e358455d1d8e8"
VICERPF = "582b5abee574c5a748728199322627dd7914d8ef"
PY_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip"
PY_SHA = "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def build(project, binary, target, package=None):
    cmd = ["cargo", "build", "--release", "--locked", "--manifest-path", project / "Cargo.toml",
           "--bin", binary, "--target-dir", target]
    if package:
        cmd.extend(["-p", package])
    run(*cmd)
    return target / "release" / (binary + ".exe")


def upstream(repo, revision, stage, name):
    archive = stage / f"{name}-source.zip"
    run("git", "-C", repo, "archive", "--format=zip", "-o", archive, revision)
    source = stage / name
    with zipfile.ZipFile(archive) as z:
        z.extractall(source)
    return source


def package_rpf_loader(project, kit, target):
    manifest = project / "Cargo.toml"
    platform = "x86_64-pc-windows-msvc"
    run("cargo", "build", "--release", "--locked", "--lib", "--manifest-path", manifest,
        "--target", platform, "--target-dir", target)
    shutil.copy2(target / platform / "release" / f"{RPF_LOADER}.dll", kit / "tools")
    source = kit / "rpf-loader"
    shutil.copytree(project / "src", source / "src")
    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copy2(project / name, source)

    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", platform,
         "--manifest-path", manifest], text=True, encoding="utf-8"))
    notices = kit / "third-party" / RPF_LOADER
    for package in metadata["packages"]:
        if package["source"] is None:
            continue
        root = Path(package["manifest_path"]).parent
        destination = notices / f"{package['name']}-{package['version']}"
        licenses = list(root.glob("LICENSE*"))
        if package["name"] == "minhook":
            licenses.append(root / "minhook/LICENSE.txt")
        destination.mkdir(parents=True, exist_ok=True)
        for license_file in licenses:
            if license_file.is_file():
                shutil.copy2(license_file, destination / license_file.relative_to(root).as_posix().replace("/", "-"))


def package(args, kit, tmp):
    tool_dir = kit / "tools"
    tool_dir.mkdir(parents=True)
    for folder in ["scripts", "examples", "docs", "patches", "release"]:
        shutil.copytree(REPO / folder, kit / folder, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(REPO / "builder/src", kit / "builder/src")
    for name in ["README.md", "LICENSE", "requirements.txt", "builder/Cargo.toml", "builder/Cargo.lock"]:
        shutil.copy2(REPO / name, kit / name)
    shutil.copy2(build(REPO / "builder", "zdd_builder", args.cache / "builder"), tool_dir)
    package_rpf_loader(args.rpf_loader, kit, args.cache / "rpf-loader")

    for name, path, revision, package_name in [
        ("sixng", args.sixng, SIXNG, "sixng-cli"), ("vicerpf", args.vicerpf, VICERPF, None)
    ]:
        source = upstream(path, revision, tmp, name)
        if name == "vicerpf":
            run("git", "apply", "--whitespace=nowarn", REPO / "patches/vicerpf-resource-layout.patch", cwd=source)
        binary = build(source, name, args.cache / name, package_name)
        shutil.copy2(binary, tool_dir)
        notices = kit / "third-party" / name
        notices.mkdir(parents=True)
        shutil.copy2(source / "LICENSE", notices)
        shutil.copy2(source / "THIRD_PARTY_NOTICES.md", notices)
        shutil.copy2(tmp / f"{name}-source.zip", notices)
        (notices / "REVISION.txt").write_text(revision + "\n", encoding="utf-8")

    embed = args.cache / "python-embed.zip"
    if not embed.is_file() or sha(embed) != PY_SHA:
        urllib.request.urlretrieve(PY_URL, embed)
    if sha(embed) != PY_SHA:
        raise ValueError("Embedded CPython checksum mismatch")
    python = kit / "python"
    with zipfile.ZipFile(embed) as z:
        z.extractall(python)
    # Isolated mode ignores system Python, PYTHONPATH and user site packages.
    (python / "python312._pth").write_text("python312.zip\n.\npackages\n../scripts\n", encoding="ascii")
    wheels = tmp / "wheels"
    run(sys.executable, "-m", "pip", "download", "--only-binary=:all:", "--no-deps", "--platform",
        "win_amd64", "--python-version", "312", "--implementation", "cp", "--abi", "cp312",
        "-r", REPO / "requirements.txt", "-d", wheels)
    for wheel in wheels.glob("*.whl"):
        with zipfile.ZipFile(wheel) as z:
            z.extractall(python / "packages")
    run(python / "python.exe", "-B", "-c",
        "import numpy, PIL.Image, player_inputs, secondary_motion, secondary_motion.validation")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ["sixng", "vicerpf", "cache", "out"]:
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--rpf-loader", type=Path, default=REPO / "rpf-loader")
    args = p.parse_args()
    for name in vars(args):
        setattr(args, name, getattr(args, name).resolve())
    args.cache.mkdir(parents=True, exist_ok=True)
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"shinano-tools-{VERSION}.zip"
    with tempfile.TemporaryDirectory(dir=args.cache, prefix="release-") as scratch:
        tmp = Path(scratch)
        kit = tmp / "kit"
        package(args, kit, tmp)
        archive = tmp / name
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
            for path in sorted(kit.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(kit))
        checksum = sha(archive)
        launcher = (REPO / "release/launcher.cmd").read_text(encoding="utf-8")
        launcher = launcher.replace("__VERSION__", VERSION).replace("__KIT_SHA256__", checksum)
        shutil.copy2(archive, args.out / name)
        (args.out / "Install-Shinano.cmd").write_text(launcher, encoding="utf-8", newline="\r\n")
        print(f"{name}  SHA256 {checksum}")


if __name__ == "__main__":
    main()
