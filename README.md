# Shinano → Lucia · 模型适配工具

这套 Windows 工具把自行准备的 Shinano 模型适配到 Lucia 的骨架，并将身体、服装、脸和头发的颜色贴图绑定到游戏实际绘制的服装条目。仓库提供 Rust 构建器、RPF 覆盖加载器、Blender / Python 脚本和打包工具补丁。游戏、运行器、模型和贴图由使用者在本地准备，安装器在本机生成 Mod 包。

**Windows 玩家入口**为 `Install-Shinano.cmd`。双击后按提示选择游戏目录、LarpCity 或 Darner 目录和已解压的信浓模型。工具在本机生成资源，为 LarpCity 安装 RPF 加载 DLL。再次双击选择卸载，会恢复安装前的文件。[玩家安装、卸载和问题诊断](docs/PLAYER.md)

**RC4 默认启用近景物理。** 猫耳、尾巴、胸前两条短丝带、背后两条长挂带和三层裙摆使用游戏原生布料系统。挂带从肩扣下方开始活动，裙摆共用一张环形模拟网格。[物理构建与测试范围](docs/physics.md)

已有工作区可用 `scripts/build_single_coat.py --physics --check-inputs` 检查物理构建输入。省略 `--physics` 仍可复建静态服饰。[手动构建指南](docs/INSTALL.md)

## 已验证的效果

默认构建会将 Lucia 的 271 个专属衣柜造型指向信浓穿搭，并从该组合中移除原版太阳镜。Darner 新档序章的警员搜身过场已经实机确认会自动换装，也验证了旅馆存档近景。

在旅馆近景，浅色头发和外套花纹使用各自的图集区域，脸与脖子衔接。原版裹裙和原版人字拖已通过衣柜槽指向隐藏网格的方式去除，信浓的白裙与棕色皮鞋完整露出，蹲下时不再有拖鞋穿出。主角专属脸型按角色生效，切换服装后也会影响 Lucia 的原脸。远景 LOD、其他服装组合和全部剧情动画尚未逐一验证。

皮鞋恢复了信浓模型的原始宽度、长度和鞋面高度。构建时会隐藏 Lucia 的默认脚趾甲和三条配色记录，避免旧存档中的趾甲露在鞋尖外。已在 Darner 旅馆存档中复测站立、行走和下蹲动作。

> 裹裙和人字拖各有三条状态记录共享同一个 drawable GUID，无法像身体皮肤那样用 drawable 加 albedo 双键隔离。隐藏作用于整组记录，所有引用同一套件的造型都会失去这两件原版服饰，NPC 影响尚未逐一实测。

旅馆自拍近景的刘海三角格已修复。构建时合并两批头发，按原始 GLB 恢复跨批共享顶点，再重建 meshlet。[复现与验收记录](docs/near-rendering.md)

近景已恢复眼睛和嘴的绑定，对齐手指旋转中心，修复手机原版手露出、脸部碎斑与鼻下横纹。[动作与面部验收](docs/near-rendering.md#手眼口动作与面部明暗)

## 源码导航

| 文件 | 作用 |
| --- | --- |
| [build_single_coat.py](scripts/build_single_coat.py) | 构建入口。更新服装与颜色贴图目录、隐藏原版裹裙和人字拖、打包并回读核对关键条目 |
| [adapt_shinano.py](scripts/adapt_shinano.py) | 在 Blender 中调整比例、重映射骨骼与权重、导出 GLB |
| [secondary_motion](scripts/secondary_motion) | 重建布料网格及顶点绑定，校验双侧挂带、裙摆分层和两级模拟数据 |
| [builder](builder/src/main.rs) | 将准备好的 GLB 转换为 ZDD，生成 meshlet；读写外部 TTPF 贴图库 |
| [shinano_atlas.py](scripts/shinano_atlas.py) | 构建四区图集，重写两套 UV 并核对采样区域 |
| [lucia_head.py](scripts/lucia_head.py) | 处理 Lucia 的四级专属脸型以及眼、眉和睫毛 |
| [shinano_outfit_fit.py](scripts/shinano_outfit_fit.py) | 对齐头颈，调整衣摆，裁去鞋里的袜面和皮肤 |
| [vicerpf 补丁](patches/vicerpf-resource-layout.patch) | 支持资源虚拟块大小和同名不同类型条目的选择；适用版本见安装指南 |

`scripts/reduce_shinano_lods.py` 与 `scripts/shinano_lods.py` 用于实验性的中、低精度模型。默认构建使用已实测的近景条目。

本项目为非官方模组工具，原创代码和文档采用 [MIT 许可证](LICENSE)。随包的第三方工具按各自许可证分发，vicerpf 补丁保留[上游 MIT 声明](patches/LICENSE-vicerpf.txt)。游戏、模型和贴图的使用条件由各自权利人规定。
