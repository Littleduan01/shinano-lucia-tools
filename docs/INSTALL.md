# Windows 构建、安装与卸载

普通玩家使用 [Release 启动器](PLAYER.md)。下文供手动编译、复建历史工作区和排查输入使用。

已有自行构建的 `packs.rpf` 和 `peds_loose.ttpf` 时，从[安装](#安装)开始。要修改源码或重新生成这两个文件，先完成以下准备。命令使用 PowerShell，示例中的盘符、游戏目录和加载器目录请换成本机路径。

## 编译工具

| 阶段 | 需要准备的工具 |
| --- | --- |
| 编译两个命令行工具 | Git、Rust stable 的 Windows x64 MSVC 工具链（含 Cargo）、Visual Studio C++ Build Tools 的 MSVC 链接器和 Windows SDK。已有对应可执行文件时可直接配置下方两个 EXE 路径 |
| 生成初始贴图库 | 64 位 Python 3.12（本地验证版本为 3.12.14）、本项目的 `zdd_builder.exe` |
| 完整打包 | 同一 Python 环境、[固定版本的 NumPy、Pillow 和 SciPy](../requirements.txt)、`zdd_builder.exe`、应用下方补丁的 `vicerpf.exe` |
| 从 FBX 重新绑骨 | Blender、FBX 导入和 glTF 导出功能，以及 Blender 自带的 `bpy` 和 `mathutils` |
| 安装到游戏 | 与资源布局匹配的游戏版本、已能启动该游戏并支持 `mods/rpf` 的加载器 |

```powershell
git clone https://github.com/Littleduan01/shinano-lucia-tools.git
Set-Location shinano-lucia-tools
$repo = (Get-Location).Path
py -3.12 -m venv .venv
$python = Join-Path $repo '.venv/Scripts/python.exe'
& $python -m pip install -r requirements.txt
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
| `exports/shinano/shinano_rigged.glb` | 与近景 ZDD 使用同一顶点和三角顺序的本地 GLB；图集构建使用其中的头发索引恢复分批接缝 |
| `exports/shinano/hand_bind_pivots.json` | 用本版 `scripts/adapt_shinano.py` 从自己的 FBX 与 Lucia 骨架生成，与同次导出的 GLB 配套。普通近景构建会检查这个文件。`--legacy-skin` 可用于比对旧绑定 |
| `exports/shinano/accessories.json`、`garment.json`、`shinano_adapt_report.json` | RC4 的 Blender 适配脚本在合并网格之前记录部件、姿势和原始权重。使用 `--physics` 时须与 GLB 来自同一次适配 |
| `work/ttpf_out/ttpf_plan.json` | 下方命令按模型目录从[贴图计划](../examples/ttpf_plan.json)生成。原材料为 `PNG/Shinano_{body,costume,face,hair}.png` 四张原尺寸贴图。已有工作区仍可使用 `work/ttpf_plan.json` |
| `work/ttpf_out/peds_loose_inplace.ttpf` 及 `.ttpf.map.json` | 用自己的**原版**贴图库及上述计划生成；命令见下方 |
| `work/fr1_all_lods.json`（可选） | 缺省使用仓库内[当前游戏版本的七条眼眉资源记录](../examples/lucia_eye_entries.json)，原始网格仍从本机游戏读取 |
| `exports/shinano/garment_clearance.npz` | 从本地模型和原版裙摆测得的贴合数据，含 `ease`、`clearance` 两个 49×100 数组 |
| `work/shinano_mod_loose/packs.rpf/` | 已准备的松散覆盖资源树，保留各条目的相对路径及 `.virt`。完整构建会沿用这套树里的其他独立替换 |

从玩家原料开始时，[输入生成脚本](../scripts/player_inputs.py)通过 SixNG 创建索引并导出 Lucia 骨架，运行 Blender 适配 FBX，再从原包读取两份材质模板和 1,635 个毛发条目。当前版使用零衣摆放量，在构建器生成的近景几何上恢复实测材质、三角顺序与等权骨骼顺序，并校验制作源 SHA-256。

```powershell
$env:SHINANO_WORKSPACE = 'D:/ModWork'
$env:GTA6_GAME_DIR = 'D:/Games/GTAVI'
$env:VICERPF_EXE = Join-Path $repo 'tools/vicerpf/target/release/vicerpf.exe'
$env:ZDD_BUILDER_EXE = Join-Path $repo 'builder/target/release/zdd_builder.exe'
```

首次生成初始贴图库时，请提供模型根目录和已验证版本的原版贴图库副本。脚本核对原版 SHA-256，生成计划、贴图库和键映射，通过构建器的回读后一起写入新的 `work/ttpf_out`。已有这组输入的工作区可以直接检查依赖。

```powershell
& $python scripts/prepare_textures.py --model-dir 'D:/Models/Shinano' --original-ttpf 'D:/OriginalBackup/peds_loose.ttpf'
if ($LASTEXITCODE -ne 0) { throw '初始贴图库准备失败' }
```

需要重新绑骨时，准备 `exports/lucia/lucia.glb` 作为骨架参考，将 `SHINANO_ASSETS` 指向模型根目录。此步骤使用 `FBX/Shinano.fbx`、上述四张颜色贴图、`PNG/Shinano_costume_normal.png` 和 `PNG/Shinano_hair_normal.png`。运行 `blender -b -P scripts/adapt_shinano.py` 生成 `exports/shinano/shinano_rigged.glb`，再进行上述近景材质合成。

## 生成安装文件

下面的命令启用与玩家安装器相同的近景物理。已有旧工作区需要先重新生成 Blender 输入。静态服饰对照版可以在两条命令中都去掉 `--physics`。实验性中低精度模型、保留原头和旧蒙皮模式暂不支持物理。详见[物理适配与验证](physics.md)。

```powershell
$out = 'D:/ModBuild/shinano-release'
& $python scripts/build_single_coat.py --physics --check-inputs
if ($LASTEXITCODE -ne 0) { throw '请先补齐报告中的依赖与输入' }
& $python scripts/build_single_coat.py $out --physics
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

启动加载器，进入 Lucia 的新档序章或旅馆存档检查自动换装效果。能看到浅色头发、外套花纹和两只棕色鞋面，即可与当前工作区的实机结果对照。模型出现但衣服全黑时，先核对已安装的两个文件哈希与构建输出是否一致。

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

## 原版裹裙与人字拖隐藏版本的校验值

使用与旅馆近景实测版相同的本地输入重建后，两份输出与当时部署的文件逐字节一致。换用不同游戏资源或模型会得到不同的校验值。

| 生成文件 | 字节 | SHA-256 |
| --- | ---: | --- |
| `packs.rpf` | 4,792,587,616 | `48e2b6f40e10b3730a970ff43477a1c13bc63cdbbb7c3ae00b7241bc9a3c7a7f` |
| `peds_loose.ttpf` | 138,045,696 | `2b9e8f0b79014dccf70593843d73f137ca03eab983524e084c89a26e92ce9825` |
