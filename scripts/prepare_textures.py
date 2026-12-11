"""Generate the initial texture store and its plan from the player's own inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

REPO = Path(__file__).resolve().parents[1]
ORIGINAL_SHA256 = "0c7ad96cf458be86c38f1cbdbc067f93ea444eda4a88c72b16d0ecdfcc91e311"


def prepare(model_dir, original, workspace, builder, run=subprocess.run):
    plan = json.loads((REPO / "examples/ttpf_plan.json").read_text(encoding="utf-8"))
    png_dir = model_dir.resolve() / "PNG"
    plan["png_dir"] = str(png_dir)
    target = workspace / "work/ttpf_out"
    if target.exists():
        raise FileExistsError(f"目标已存在，请保留已有结果或选择新工作区：{target}")
    required = [original, builder, *(png_dir / item["png"] for item in plan["items"] if "png" in item)]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError("缺少贴图库输入：\n" + "\n".join(missing))
    with original.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ORIGINAL_SHA256:
            raise ValueError(f"需要已验证游戏版本的原版贴图库，SHA-256 应为 {ORIGINAL_SHA256}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / "ttpf_out"
        staged.mkdir()
        plan_path = staged / "ttpf_plan.json"
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        store = staged / "peds_loose_inplace.ttpf"
        run([builder, "--ttpf-put", original, store, plan_path], check=True)
        mapping = json.loads(store.with_suffix(".ttpf.map.json").read_text(encoding="utf-8"))
        if not store.is_file() or mapping != {item["name"]: item["donor"] for item in plan["items"]}:
            raise ValueError("构建器输出与贴图计划不匹配")
        staged.rename(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--original-ttpf", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, default=Path(os.environ.get("SHINANO_WORKSPACE", REPO)))
    parser.add_argument("--builder", type=Path, default=Path(os.environ.get(
        "ZDD_BUILDER_EXE", REPO / "builder/target/release/zdd_builder.exe")))
    args = parser.parse_args()
    try:
        print(prepare(args.model_dir, args.original_ttpf, args.workspace.resolve(), args.builder.resolve()))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
