# Windows 玩家安装与卸载

准备 Windows x64、能正常启动的游戏和解压后的 Shinano ver1.02 AMS v0.0.12 模型。当前支持的原版 `packs.rpf` 的 SHA-256 是 `ed6c55c60112704f7e551cfbb2446f7f069bfd7caa1c257bc427595cf7434651`。模型文件夹下应直接看到 `FBX/Shinano.fbx` 和 `PNG`。构建盘预留至少 8 GiB，加载器盘预留约 4.8 GB，游戏盘预留约 140 MB。下载工具和便携 Blender 还需要额外空间。

**运行器兼容性。** Windows x64 LarpCity 使用工具包内的覆盖加载 DLL。官方 v1.3.0 和 v1.3.1-rc.4 的 Windows NVIDIA 版已确认读取 `packs.rpf` 覆盖包，v1.3.1-rc.4 已在剧情过场确认 Lucia 自动换成信浓。Darner 沿用已经配置的 RPF 覆盖功能，已验证新档序章的警员搜身过场和旅馆近景。Vodka v0.5.5 搭配旧版 `darner_rpf_mods.dll` 在读取重建的覆盖包后退出。

1. 从同一 Release 下载 `Install-Shinano.cmd`，退出游戏及运行器，双击启动器。选择 **1 安装**。按需选择 HTTP 代理和 GitHub 镜像。代理只用于本次下载。镜像前缀后会拼接完整 GitHub URL。
2. 启动器校验并解压同版本的源码、Python 和构建工具。系统中已有 Blender 5.3.0 时会尝试使用，首次缺少时从 Blender 官网下载并校验便携版。离线安装可将同版 `shinano-tools-v0.1.0-rc.4.zip` 和官方 `blender-5.3.0-windows-x64.zip` 放在启动器旁。
3. 按提示拖入游戏根目录、运行器目录和模型根目录。LarpCity 选择含 `bin/larp.exe` 的 `Larp` 文件夹，工具会安装覆盖 DLL 和资源包。Darner 可指定已配置的 RPF 覆盖目录。如果游戏已装其他贴图 Mod，另外指定自己保留的原版 `peds_loose.ttpf`。查看目标路径后按回车确认。
4. 等待窗口出现“安装完成”。源码在本机工具目录，模型、纹理、骨架、游戏原包均来自玩家本地。最后将同次构建的覆盖包和贴图库装到对应位置。已有同名覆盖包的其他 Mod 在安装期间停用。
5. 用所选运行器启动游戏。游戏读取 Lucia 的衣柜造型时会自动穿上信浓。新档序章警员搜身过场已验证会触发换装，本版同时移除了这套穿搭附带的原版太阳镜。

**从旧版升级**时先退出游戏，用原启动器选 **2 卸载**，再用同一版本的新版 CMD 和工具包重新安装。

RC4 会在生成近景模型时一起生成[原生物理](physics.md)。在近景走动、转身和停步时，可以观察耳尖、尾巴、胸前短丝带、背后长挂带和裙摆。无需另装物理插件。RC4 的游戏画面测试使用 Darner，LarpCity 的过场兼容性记录来自此前版本。

**卸载或恢复**时先退出游戏及运行器，再双击同一个启动器选 **2 卸载**。保留安装前已有的同名整包，原先没有覆盖包时会清除本次生成的覆盖。备份位于目标文件旁（后缀为 `.before`），记录位于 `%LOCALAPPDATA%/Shinano-Lucia/installation.json`。请将它们保留到卸载完成。文件在安装后又被其他工具修改时，先另存该文件，再根据日志恢复。卸载完成后可删除本机工具缓存。

**失败诊断**会显示当前操作和可复制给个人 agent 的提示词。诊断文件为 `%LOCALAPPDATA%/Shinano-Lucia/agent-help.txt` 及 `last-run.log`。检查完本机路径后自行决定分享哪些内容。

## 在 LarpCity 中使用已导出的资源

游戏根目录应放原版 `packs.rpf`。如果此前直接覆盖过，请退出游戏并从原版备份恢复，再安装以下三个文件。

| 文件 | 安装位置 |
| --- | --- |
| 本版工具包的 `tools/darner_rpf_mods.dll` | `Larp/mods/darner_rpf_mods.dll` |
| 本地导出的 `packs.rpf` | `Larp/mods/rpf/packs.rpf` |
| 同次导出的 `peds_loose.ttpf` | 游戏根目录下的 `data/ttdb/peds/peds_loose.ttpf` |

手动安装前备份已有的同名 DLL、覆盖包和贴图库。LarpCity 的 `mods` 会加载 DLL 和 ASI，覆盖 DLL 再把游戏对 `packs.rpf` 的读取指向 `mods/rpf`。启动后可在 `Larp/logs/play.log` 查找 `Mod darner_rpf_mods loaded`，在 `Larp/mods/darner_rpf_mods.log` 查找 `packs.rpf` 的重定向记录。检查是否启用了 `LARP_NO_MODS=1`。运行器使用 [LarpCity 官方 Windows Release](https://github.com/larpcity/larp/releases)。

## 维护者制作 Release

在已配置 Rust/MSVC、Git 和 Python 3.12（含 pip）的 Windows x64 机器运行以下命令。SixNG 和 vicerpf 两个路径为相应上游的本地 Git 仓库。脚本从仓库的 `rpf-loader` 构建加载 DLL，并将 DLL、源码和依赖许可证一并放入工具包。

```powershell
py -3.12 release/make_release.py --sixng D:/src/SixNG --vicerpf D:/src/vicerpf --cache D:/build/shinano --out D:/release/shinano
```

将输出的 CMD 和 ZIP 一同附在 `v0.1.0-rc.4` 标签的 GitHub Release。重新制作 ZIP 后同时替换与其 SHA-256 配对的 CMD。维护者可用 `py -3.12 release/test_install.py` 在临时目录测试还原逻辑，用 `py -3.12 release/test_physics.py` 检查物理数据格式。
