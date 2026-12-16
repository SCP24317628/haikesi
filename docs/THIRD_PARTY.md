# 第三方组件、模型与数据来源

适用于 Windows x64 纯净版 3.0 的候选版和正式版，涵盖安装版与绿色版。精确安装版本、依赖关系、许可原文路径与 SHA-256 见 [licenses/inventory.json](licenses/inventory.json)。该清单包含构建和测试环境中的包，不能据此认定每个包都已被 PyInstaller 装入运行包。以构建产物清单为准。

选人和局内战绩简报的队内称号和海斗分计算参考 [WJZ-P/sona 的公开设计](https://github.com/WJZ-P/sona/tree/f820bd0bc17c279da14bedbd57c620f321a1715f)，上游项目采用 [AGPL-3.0](https://github.com/WJZ-P/sona/blob/f820bd0bc17c279da14bedbd57c620f321a1715f/LICENSE)。本助手使用 Python 独立实现，基于本机客户端可见的游戏记录统计。历史范围和可用数据不同，分档可能与 Sona 不同。

安装程序由 [Inno Setup](https://jrsoftware.org/isinfo.php) 6.7.3 制作，版权归 Jordan Russell 和 Martijn Laan 等作者所有。简体中文安装向导采用 [Inno Setup 的社区译文](https://github.com/jrsoftware/issrc/blob/is-6_7_4/Files/Languages/Unofficial/ChineseSimplified.isl)，原译文和作者信息保留在源码仓库的 `packaging/ChineseSimplified.isl`。本项目在安装脚本中单独定义产品说明。

## 1. 许可证原文与生成方式

`scripts/collect_licenses.py` 使用构建所用 Python 环境，离线读取发行包的 METADATA/RECORD，复制许可证、NOTICE、第三方声明和版权文件，另外保存 Python 许可、复用代码修改说明、模型哈希及来源注册表。可在项目根目录运行以下命令。

```powershell
.\.venv\Scripts\python.exe scripts\collect_licenses.py
```

收集器不会联网，不会自动认为缺失的许可已经满足。缺失项显示在 `missing_notices`。`supplemental/` 保存开发时从权利方/官方源码仓库补齐的文件，来源 URL 和文件哈希一并归档。安装版和绿色版附带第三方声明和完整许可原文，也可在仓库的 `docs/THIRD_PARTY.md` 和 `docs/licenses/` 查阅。

## 2. 主要运行组件

| 组件 | 本次验证版本 | 许可与用途 |
| --- | --- | --- |
| Python | 3.13.18 | PSF 及随发行版附带的组成许可。解释器与标准库 |
| PySide6 Essentials / Shiboken6 | 6.12.1 / 6.12.1 | LGPL-3.0-only 或 GPL 备选。本项目采用 LGPL 许可选项。Qt Python 绑定 |
| Qt | 6.12.1 | Qt 对应模块的 LGPL/GPL/第三方条款。窗口、绘制、输入 |
| RapidOCR | 3.10.0 | Apache-2.0。OCR 管线 |
| ONNX Runtime | 1.32.0 | MIT。另含 ThirdPartyNotices。CPU 推理 |
| NumPy | 2.5.5 | BSD-3-Clause 及随包多项第三方许可。数组与图像处理 |
| opencv-python-headless | 5.1.0.95 | Apache-2.0 及 LICENSE-3RD-PARTY。图像处理。本版仅使用 headless 发行包 |
| Pillow | 13.0.0 | MIT-CMU 及随包声明。图像读取 |
| windows-capture | 2.0.1 | [MIT 许可原文](licenses/packages/windows-capture-2.0.1/windows_capture-2.0.1.dist-info/licenses/LICENCE)，Copyright (c) 2023 NiiightmareXD。通过 Windows Graphics Capture 采集目标窗口 |
| MSS | 10.2.0 | MIT。环境保留的截屏依赖。正式版采集失败时不会切换到桌面截屏 |
| RapidFuzz | 3.14.7 | MIT。名称匹配 |
| psutil | 7.2.2 | BSD-3-Clause。进程发现 |
| requests | 2.34.2 | Apache-2.0。依赖网络库，本程序各出口独立限制 |
| urllib3 / certifi / idna / charset-normalizer | 2.8.0 / 2026.11.20 / 3.21 / 3.5.3 | MIT / MPL-2.0 / BSD-3-Clause / MIT。HTTP、证书、编码依赖 |
| Shapely | 2.2.0 | BSD-3-Clause。OCR 几何依赖 |
| GEOS（Shapely 附带） | 3.14.1 | LGPL-2.1。对应原文见 Shapely 的 LICENSE_GEOS |
| PyClipper | 1.4.0 | MIT。OCR 多边形处理 |
| OmegaConf / PyYAML | 2.4.0 / 6.0.4 | BSD-3-Clause / MIT。OCR 配置读取 |
| FlatBuffers / protobuf | 25.12.19 / 7.36.2 | Apache-2.0 / BSD-3-Clause。推理依赖 |
| six / colorama / colorlog / tqdm | 1.17.0 / 0.4.6 / 6.12.0 / 4.70.1 | MIT 等。详见各自许可，tqdm 为 MPL-2.0 与 MIT 组成 |

版本表反映本次环境，后续重建若更改依赖必须重新锁定、测试并运行许可收集。完整列表及嵌入第三方声明以归档原文为准，不能用表中主许可证替代嵌套许可。

安装包由 [Inno Setup 6](https://jrsoftware.org/isinfo.php) 生成。许可条款可在构建工具安装目录的 `LICENSE.TXT` 查阅。

PyInstaller 6.22.3 属于构建工具，其 GPL 附有应用分发例外。原文 `COPYING.txt` 已保留。pytest、测试插件、打包钩子与构建辅助包在清单中标记为 build/test，不应为了许可收集而把它们全部作为应用运行模块加入。

## 3. Qt 与可替换动态库

PySide6/Shiboken6 的发行包 METADATA 明确提供 LGPL/GPL 许可选项，但该 wheel 的 licenses 目录仅附商业许可说明。本项目不据此声称持有商业许可。已另外归档 LGPL-3.0、GPL-3.0 及对应 QtBase 6.12.1 源码中的许可证、第三方版权/归属文件。

- PySide/Shiboken 对应源码见 [pyside-setup v6.12.1](https://github.com/pyside/pyside-setup/tree/v6.12.1)。
- QtBase 对应源码见 [qtbase v6.12.1](https://github.com/qt/qtbase/tree/v6.12.1)。
- GEOS 对应源码见 [GEOS 3.14.1](https://github.com/libgeos/geos/tree/3.14.1)。
- QtBase 通用许可及第三方归属归档位于 `licenses/supplemental/qtbase/`。逐文件来源与哈希位于 `qtbase-sources.json`。

安装版和绿色版保留独立的 Qt/PySide/Shiboken 与 GEOS 动态库，不做静态链接或加密封装。用户可以为调试这些 LGPL 组件的修改进行所需逆向工程，项目不对该用途增加限制。

若需替换动态库，可从 [GitHub 仓库](https://github.com/SCP24317628/haikesi) 获取项目源码、依赖锁及构建脚本。在构建环境安装与 x64 和 Python 3.13 ABI 兼容的修改版 PySide6、Shiboken6 或 Shapely 及其配套动态库，按需同步依赖锁，再运行 `scripts/build.ps1 -Installer` 重新构建。请保留原程序副本，关闭助手后再进行替换。

这些官方源码地址用于获取和重建第三方组件，不会由助手在运行时请求。若再次发布或修改二进制，应按所选择的许可随同提供所需源代码材料和声明，不可删除已归档的原文。

## 4. 复用识别代码

`haikesi/vision/` 中捕获、窗口、名称匹配、OCR 包装和卡片定位算法基于 AramHex，Copyright (c) 2026 czgreat，MIT 许可。

完整许可见 `licenses/AramHex/LICENSE.txt`。修改说明见 `licenses/AramHex/MODIFICATIONS.md`，源码旁也保留对应文件。

本项目将远程配置替换成固定本地参数，移除原数据字典导入，要求显式离线模型路径、禁止模型下载回退，适配 RapidOCR 3.10，新增 OCR 置信度门槛及独立结果过期/变化撤销处理。识别模块不包含 AramHex 云控、遥测或更新器。下述统计数据另行授权。

## 5. OCR 模型的单独归属

RapidOCR 程序代码与模型权重是分别受版权保护的组成部分。随 wheel 提供的 `MODEL_LICENSES.md` 明确列出下述三个模型。上游权重归百度及相应 PaddleOCR 权利人，采用 Apache-2.0。RapidOCR 转换/封装不改变上游权重归属。该文件及 Apache-2.0 原文已原样归档。

本项目从实际安装的 RapidOCR 3.10.0 模型目录复制三个文件，未修改权重。SHA-256 已与该版本 `default_models.yaml` 及模型许可说明中的记录匹配。

| 文件 | SHA-256 |
| --- | --- |
| `PP-OCRv6_det_small.onnx` | `090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f` |
| `PP-OCRv6_rec_small.onnx` | `6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884` |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | `e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c` |

实际版本来源 URL 登记在 `licenses/models/rapidocr-default_models.yaml`。模型许可说明中的较早分发 URL 使用 3.9.2 路径，但三个内容哈希与当前 3.10.0 注册表一致。不把不同 URL 当成文件已被修改的证据。

模型全部随包提供，运行时不连接 ModelScope、Hugging Face 或 GitHub。未发现模型或模型无效时显示错误，依赖内部下载入口也被禁用。合成测试使用 Windows 自带字体，字体文件不复制进交付包。

## 6. 腾讯数据与静态资源

腾讯 101 统计、英雄/强化/装备资料和图标均来自腾讯公开接口与 `game.gtimg.cn`。腾讯 101 快照保存各资源的 URL、下载时间、统计日期及内容哈希。未明确提供的版本不猜测。

五杀摇滚使用[腾讯强化字典](https://game.gtimg.cn/images/lol/act/img/js/kiwi/kiwi_augments.json)的键位映射。技能名由 `scripts/update_spell_names.py` 从[腾讯英雄资料](https://game.gtimg.cn/images/lol/act/img/js/hero/1.js)按英雄 ID 和技能键提取，随包技能页标注版本为 16.23。技能候选卡上的胜率根据 AramHex 中本英雄结算持有该技能强化的胜场和样本数计算。统计未区分开局和 18 级，无法据此推算技能强化的出现概率。

腾讯及游戏相关权利人的数据、名称、图像和商标不因本项目复用 MIT 识别代码而成为 MIT 内容。界面应保持“腾讯101”来源标注，不宣称本助手得到腾讯、虎牙、PaddleOCR 或其他组件作者的赞助或官方授权。这里的“官方数据”描述数据来源。

不包含原虎牙程序二进制、虎牙品牌图标或原广告/直播组件。应用的腾讯数据白名单不用于下载组件源码或许可文件。许可补齐仅发生在开发阶段，归档后供离线阅读。

## 7. ARAMKit 品质分布与强化联动

本局速览参考 ARAMKit 16.24 全段位公开统计，资料页标注更新日期为 2026-12-15。

- [强化品质分布](https://aramkit.cn/zh-CN/augment-rarity)提供四轮品质序列的历史分布。按已经发出的 1 至 3 轮品质顺序汇总 81 种序列，计算 39 种已知顺序下的下一轮条件概率。数据四舍五入到 0.1%，各项相加可能略偏离 100%。只用于普通强化轮次。
- [卡莎资料](https://aramkit.cn/zh-CN/champions/kaisa)提供卡莎同时选择「虚幻武器」和「小蜜蜂！！！」的历史胜率。该统计仅标在对应英雄和组合上。其他标注「效果推断」的文字根据腾讯强化说明整理，未声称存在相应的胜率统计。

助手仅随包保存所列统计结果，不在对局中请求 ARAMKit，也不包含其程序、页面或界面素材。ARAMKit 的名称与资料权利归相关权利人所有。下文的 AramHex 数据许可和上文的 MIT 代码许可均不延伸至 ARAMKit。再次分发时应分别核对相关权利与使用条件。

## 8. 维护检查

修改依赖或模型时，更新依赖锁和本表。重新收集原文，验证模型哈希，检查 PyInstaller 实际包含文件，保留原有 NOTICE 与修改记录。若包元数据未声明许可，不自动把它视为公有领域或继承主程序许可，应使用发行包原文和对应版本来源补齐。

## AramHex 数据集

专项统计来自 [czgreat/aramhex-data 第 27 期](https://github.com/czgreat/aramhex-data/tree/data-v27)，按 [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/) 非商业许可使用。随包原文见 `resources/aramhex/LICENSE.txt`。本地提取 16.24 国服常规模式英雄强化终局持有胜场、样本数及命运之武器首件装备，保留原始计数，合并存储，负场与比例由计数换算。提取和变化见 `scripts/import_aramhex.py` 与 `resources/aramhex/NOTICE.txt`。原作者未为本工具背书。
