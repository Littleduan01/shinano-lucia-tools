# Shinano → Lucia · 模型适配工具

这套 Windows 工具把自行准备的 Shinano 模型适配到 Lucia 的骨架，并将身体、服装、脸和头发的颜色贴图绑定到游戏实际绘制的服装条目。仓库发布 Rust 构建器、Blender / Python 脚本及资源打包工具的增量补丁。游戏、加载器、模型、贴图和生成的 Mod 包均由使用者在本地准备。

**已有这套工作区的本地输入**，可以重新生成成对的 `packs.rpf` 和 `peds_loose.ttpf`。**已有自己构建的两个成品**，可直接从安装章节开始。首次克隆只获得源码，完整重建还依赖项目的本地中间资源，具体文件列在指南中。[构建、安装与卸载](docs/INSTALL.md)

首次克隆后，可以用 `scripts/prepare_textures.py` 从自己的模型贴图和原版贴图库生成初始 TTPF，用 `scripts/build_single_coat.py --check-inputs` 检查打包环境。近景模型的材质合成、衣摆参数和松散覆盖资源仍需要准备好的工作区。[依赖和输入来源](docs/INSTALL.md#准备本地输入)

## 已验证的效果

在旅馆近景，浅色头发和外套花纹使用各自的图集区域，脸与脖子衔接。原版裹裙和原版人字拖已通过衣柜槽指向隐藏网格的方式去除，信浓的白裙与棕色皮鞋完整露出，蹲下时不再有拖鞋穿出。主角专属脸型按角色生效，切换服装后也会影响 Lucia 的原脸。远景 LOD、其他服装组合和全部剧情动画尚未逐一验证。

> 裹裙和人字拖各有三条状态记录共享同一个 drawable GUID，无法像身体皮肤那样用 drawable 加 albedo 双键隔离。隐藏作用于整组记录，所有引用同一套件的造型都会失去这两件原版服饰，NPC 影响尚未逐一实测。

旅馆自拍近景的刘海三角格已修复。构建时合并两批头发，按原始 GLB 恢复跨批共享顶点，再重建 meshlet。[复现与验收记录](docs/near-rendering.md)

近景已恢复眼睛和嘴的绑定，对齐手指旋转中心，修复手机原版手露出、脸部碎斑与鼻下横纹。[动作与面部验收](docs/near-rendering.md#手眼口动作与面部明暗)

## 源码导航

| 文件 | 作用 |
| --- | --- |
| [build_single_coat.py](scripts/build_single_coat.py) | 构建入口。更新服装与颜色贴图目录、隐藏原版裹裙和人字拖、打包并回读核对关键条目 |
| [adapt_shinano.py](scripts/adapt_shinano.py) | 在 Blender 中调整比例、重映射骨骼与权重、导出 GLB |
| [builder](builder/src/main.rs) | 将准备好的 GLB 转换为 ZDD，生成 meshlet；读写外部 TTPF 贴图库 |
| [shinano_atlas.py](scripts/shinano_atlas.py) | 构建四区图集，重写两套 UV 并核对采样区域 |
| [lucia_head.py](scripts/lucia_head.py) | 处理 Lucia 的四级专属脸型以及眼、眉和睫毛 |
| [shinano_outfit_fit.py](scripts/shinano_outfit_fit.py) | 对齐头颈，调整衣摆，裁去鞋里的袜面和皮肤 |
| [vicerpf 补丁](patches/vicerpf-resource-layout.patch) | 支持资源虚拟块大小和同名不同类型条目的选择；适用版本见安装指南 |

`scripts/reduce_shinano_lods.py` 与 `scripts/shinano_lods.py` 用于实验性的中、低精度模型。默认构建使用已实测的近景条目。

这是非官方模组工具项目。第三方 vicerpf 补丁所涉及的上游代码附有其 [MIT 声明](patches/LICENSE-vicerpf.txt)。
