# Windows 构建、安装与卸载

已有自行构建的 `packs.rpf` 和 `peds_loose.ttpf` 时，从[安装](#安装)开始。要修改源码或重新生成这两个文件，先完成以下准备。命令使用 PowerShell，示例中的盘符、游戏目录和加载器目录请换成本机路径。

## 编译工具

需要 Git、Rust 的 Windows MSVC 工具链及 Visual Studio C++ Build Tools、Python 3 和 pip。Blender 仅在重新适配模型或生成实验 LOD 时使用。

```powershell
git clone https://github.com/Littleduan01/shinano-lucia-tools.git
Set-Location shinano-lucia-tools
$repo = (Get-Location).Path
python -m venv .venv
$python = Join-Path $repo '.venv/Scripts/python.exe'
& $python -m pip install numpy Pillow
cargo build --release --locked --manifest-path builder/Cargo.toml
```

构建入口还需要带本项目补丁的 vicerpf。以下提交是补丁对应的上游版本。已经有同版已打补丁的工具时，直接设置 `VICERPF_EXE` 即可。[vicerpf 上游](https://github.com/0x000NULL/vicerpf)

```powershell
git clone https://github.com/0x000NULL/vicerpf.git tools/vicerpf
git -C tools/vicerpf checkout --detach 582b5abee574c5a748728199322627dd7914d8ef
$patch = Join-Path $repo 'patches/vicerpf-resource-layout.patch'
git -C tools/vicerpf apply --check $patch
git -C tools/vicerpf apply $patch
cargo build --release --locked --manifest-path tools/vicerpf/Cargo.toml --bin vicerpf
```

## 准备本地输入

`SHINANO_WORKSPACE` 指向自己的素材与中间文件工作区，可以与源码仓库分开。`GTA6_GAME_DIR` 指向包含 `game_scarlett_master.exe` 和原始 `packs.rpf` 的目录。加载器须已能启动这份游戏并支持 `mods/rpf` 覆盖目录。

| 工作区中的位置 | 内容及来源 |
| --- | --- |
| `work/shinano_dress/external_native_control.zdd` 及 `.zdd.virt` | 已用本地模型和原版材质模板准备的近景 drawable 与虚拟块大小。需要处于图集重映射之前的阶段 |
| `work/ttpf_plan.json` | 复制本仓库的 [示例](../examples/ttpf_plan.json)，把 `png_dir` 改为四张原尺寸 PNG 的绝对目录。文件名分别为 `Shinano_body.png`、`Shinano_costume.png`、`Shinano_face.png` 和 `Shinano_hair.png` |
| `work/ttpf_out/peds_loose_inplace.ttpf` 及 `.ttpf.map.json` | 用自己的**原版**贴图库及上述计划生成；命令见下方 |
| `work/fr1_all_lods.json` | 本地资源索引，包含原版玩家眼、眉、睫毛的路径、名称与虚拟块大小 |
| `exports/shinano/garment_clearance.npz` | 从本地模型和原版裙摆测得的贴合数据，含 `ease`、`clearance` 两个 49×100 数组 |
| `work/shinano_mod_loose/packs.rpf/` | 已准备的松散覆盖资源树，保留各条目的相对路径及 `.virt`。完整构建会沿用这套树里的其他独立替换 |

此版本可以从已准备的工作区重建最终包。只有游戏、模型和贴图的新用户仍需自行准备表中的 drawable、索引、贴合数据和松散树。目前没有把这些前置过程串成一个从原始素材开始的一键命令。

```powershell
$env:SHINANO_WORKSPACE = 'D:/ModWork'
$env:GTA6_GAME_DIR = 'D:/Games/GTAVI'
$env:VICERPF_EXE = Join-Path $repo 'tools/vicerpf/target/release/vicerpf.exe'
$env:ZDD_BUILDER_EXE = Join-Path $repo 'builder/target/release/zdd_builder.exe'
```

若还需要生成上表的初始贴图库，请从单独保留的原版副本读取，输出到工作区。已有此中间库时可跳过。

```powershell
$work = $env:SHINANO_WORKSPACE
New-Item -ItemType Directory -Force "$work/work/ttpf_out" | Out-Null
& $env:ZDD_BUILDER_EXE --ttpf-put 'D:/OriginalBackup/peds_loose.ttpf' "$work/work/ttpf_out/peds_loose_inplace.ttpf" "$work/work/ttpf_plan.json"
```

需要重新绑骨时，另行准备 `$env:SHINANO_WORKSPACE/exports/lucia/lucia.glb` 作为骨架参考，将 `SHINANO_ASSETS` 指向含 `FBX/Shinano.fbx`、`PNG/` 的模型目录，再运行 `blender -b -P scripts/adapt_shinano.py`。输出为 `exports/shinano/shinano_rigged.glb`；该 GLB 到最终打包输入之间还包含上述材质准备步骤。

## 生成安装文件

```powershell
$out = 'D:/ModBuild/shinano-release'
& $python scripts/build_single_coat.py $out
if ($LASTEXITCODE -ne 0) { throw '构建失败，请先检查上方报告的输入文件。' }
Get-FileHash -Algorithm SHA256 "$out/packs.rpf", "$out/peds_loose.ttpf"
```

选择空目录，至少预留 6 GB 给生成文件，另给编译缓存和备份留出空间。构建会回读关键条目；成功后使用同一次构建的两份输出。输入布局不匹配时，脚本会报告出错的资源或字段。

## 安装

先退出游戏和加载器。下表第一行的目标是**加载器的覆盖目录**，游戏根目录下的原版 `packs.rpf` 仍用于读取原始资源。

| 构建文件 | 安装位置 |
| --- | --- |
| `packs.rpf` | `<加载器工作目录>/mods/rpf/packs.rpf` |
| `peds_loose.ttpf` | `<游戏目录>/data/ttdb/peds/peds_loose.ttpf` |

下面的命令在独立目录保留安装前的文件，再复制并校验新文件。如果加载器已有其他 Mod 的同名覆盖包，本次复制会替换整份包；要同时保留其效果，需在本地打包时合并对应资源。

```powershell
$ErrorActionPreference = 'Stop'
$out = 'D:/ModBuild/shinano-release'
$game = 'D:/Games/GTAVI'
$loader = 'D:/ModLoader'
$rpf = Join-Path $loader 'mods/rpf/packs.rpf'
$tex = Join-Path $game 'data/ttdb/peds/peds_loose.ttpf'
$backup = Join-Path 'D:/ModBackups' ("shinano-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$srcRpf = Get-Item -LiteralPath "$out/packs.rpf"
$srcTex = Get-Item -LiteralPath "$out/peds_loose.ttpf"
Get-Item -LiteralPath $tex | Out-Null
New-Item -ItemType Directory -Path $backup | Out-Null
Copy-Item -LiteralPath $tex -Destination "$backup/peds_loose.ttpf"
if (Test-Path -LiteralPath $rpf) {
    Copy-Item -LiteralPath $rpf -Destination "$backup/packs.rpf"
} else {
    New-Item -ItemType File -Path "$backup/no-previous-rpf" | Out-Null
}
New-Item -Force -ItemType Directory -Path (Split-Path $rpf) | Out-Null
Copy-Item -LiteralPath $srcRpf.FullName -Destination $rpf -Force
Copy-Item -LiteralPath $srcTex.FullName -Destination $tex -Force
if ((Get-FileHash $rpf).Hash -ne (Get-FileHash $srcRpf.FullName).Hash -or
    (Get-FileHash $tex).Hash -ne (Get-FileHash $srcTex.FullName).Hash) {
    throw "复制校验失败，请用 $backup 还原后重新安装。"
}
Write-Host "备份目录为 $backup"
```

启动加载器，用 Lucia 穿对应服装的存档检查近景。能看到浅色头发、外套花纹和两只棕色鞋面，即可与当前工作区的实机结果对照。模型出现但衣服全黑时，先核对已安装的两个文件哈希与构建输出是否一致。

## 卸载

退出游戏和加载器，使用**这一次安装**留下的备份。在新的 PowerShell 窗口操作时，先按安装章节设置 `$rpf`、`$tex`，再把 `$backup` 设置为当时打印的目录。

```powershell
$ErrorActionPreference = 'Stop'
Copy-Item -LiteralPath "$backup/peds_loose.ttpf" -Destination $tex -Force
if (Test-Path -LiteralPath "$backup/packs.rpf") {
    Copy-Item -LiteralPath "$backup/packs.rpf" -Destination $rpf -Force
} elseif ((Test-Path -LiteralPath "$backup/no-previous-rpf") -and (Test-Path -LiteralPath $rpf)) {
    Remove-Item -LiteralPath $rpf
}
```

如果任一步复制中断，保持游戏关闭，用同一备份恢复两处文件后再启动。

## 当前实测版本的校验值

使用与旅馆近景实测版相同的本地输入重建后，两份输出与当时部署的文件逐字节一致。换用不同游戏资源或模型会得到不同的校验值。

| 生成文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `packs.rpf` | 4,792,587,616 | `48e2b6f40e10b3730a970ff43477a1c13bc63cdbbb7c3ae00b7241bc9a3c7a7f` |
| `peds_loose.ttpf` | 138,045,696 | `2b9e8f0b79014dccf70593843d73f137ca03eab983524e084c89a26e92ce9825` |
