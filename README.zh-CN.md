<h1 align="center">Android ADB Automation Kit</h1>

<p align="center">
  <strong>用Python通过ADB操控安卓手机：不需要root、Appium，也不在应用里插桩。</strong>
</p>

<p align="center">
  身份核验的目标设备 · 一次调用的校验截图 · 精确界面点击 · 带校验的媒体拷贝 ·
  需批准的存储清理 · 官方无线ADB · MCP服务
</p>

<p align="center">
  适合用脚本操作自己安卓手机的开发者和测试人员，也适合需要安全操作手机的AI代理。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT License">
  <img src="https://img.shields.io/badge/python-3.10%2B-blue.svg" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/root-not%20required-brightgreen.svg" alt="No root required">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg" alt="Platform">
</p>

<p align="center">
  <a href="./README.md">English</a> · <a href="#功能">功能</a> · <a href="#安装">安装</a> ·
  <a href="#快速上手">快速上手</a> · <a href="#模块">模块</a> · <a href="#安全边界">安全边界</a> ·
  <a href="./CHANGELOG.md">更新记录</a>
</p>

---

## 为什么做这个工具集

手机自动化常见的失败都很“安静”：无线IP被另一台手机复用，命令发错了设备；点击超时后被自动重试，结果点了两次；`adb shell input text`把字符打乱；“拷贝成功”的照片其实被截断；清理脚本删掉了没人审过的文件。本工具集针对这些问题设计：

- 每条设备命令都有**明确目标**，登记的设备名绑定手机的**硬件序列号**，每次使用前核对；
- 结果未知的设备命令**绝不重放**；
- 二进制数据不经过文本shell，每次拷贝在两端都做**哈希校验**；
- 一切破坏性操作都是**预览 → 审阅 → 批准**，受保护的应用和目录永不触碰。

v0.2把v0.1的脚本整理成标准Python包：库层、命令行（`adbkit`）和MCP服务（`adbkit-mcp`）分层。v0.1的原模块保留在`android_adb_kit.classic`，行为不变。

## 功能

**库层（除注明外只用标准库）**

- **目标设备**：`AdbTarget`封装serial、固定的transport id和ADB服务地址；只有确证未送达服务器的主机查询才会重试。
- **设备登记**：易记名称绑定`ro.serialno`，保存在当前用户的私有配置文件；同一台手机的USB、mDNS、IP别名合并显示。
- **无线ADB**：配对（配对码只走标准输入）、发现（ADB mDNS，macOS上补充Bonjour）、端口变化后重连**同一台**手机。
- **截图**：一次`exec-out screencap`调用，PNG完整校验后才原子替换目标文件；可选缩放或JPEG（Pillow）。
- **界面**：按包名限定的新鲜`uiautomator`快照，输入框内容脱敏；只有恰好一个可用元素匹配时才点击。
- **文本输入**：`ui-type`从标准输入写入一个输入框，回读比对且不回显内容（uiautomator2）。
- **媒体**：按时间窗生成清单，分批拉取并在手机和本地两端做SHA-256校验、写回执，可生成带编号的联系表（Pillow）。
- **存储**：空间报告、垃圾扫描、清缓存、卸载、删除已归档媒体、清理相册回收站，全部先预览，保护名单可配置。
- **Termux与网络探测**：通过`run-as`以Termux用户运行命令、流式传脚本，以及在手机上做只读的DNS/TCP/HTTP/Clash探测。

**应用层**

- **`adbkit`命令行**：以上全部能力，其余命令原样转给`adb`。
- **`adbkit-mcp`**：设备、无线、截图、界面、媒体、存储的MCP工具（可选`mcp`依赖）。
- **v0.1经典模块**：点击校准、`DeviceController`、OpenCV/OCR的`VisionController`、双策略`IMEController`、应用扫描。

## 安装

### 1. Platform Tools

```bash
brew install android-platform-tools          # macOS
sudo apt-get install adb                      # Debian/Ubuntu
winget install Google.PlatformTools           # Windows
```

也可以用`ADB_BIN`指向任意`adb`。在手机上打开**开发者选项 → USB调试**，连接后点允许授权：

```bash
adb devices -l
```

### 2. 安装本包

暂未发布到PyPI，从源码安装（或`pip install "git+https://github.com/Rtiming/android-adb-automation-kit"`）：

```bash
git clone https://github.com/Rtiming/android-adb-automation-kit.git
cd android-adb-automation-kit
pip install -e .                 # 库层 + adbkit 命令行（无第三方依赖）
pip install -e ".[image]"        # + 截图缩放/JPEG、联系表（Pillow）
pip install -e ".[ui]"           # + ui-type 和经典输入法控制器（uiautomator2）
pip install -e ".[mcp]"          # + adbkit-mcp 服务
pip install -e ".[vision]"       # + 经典 OpenCV/Tesseract 视觉模块
```

支持macOS、Linux、Windows上的Python 3.10+。经典视觉模块还需要安装Tesseract程序（`brew install tesseract`或`apt-get install tesseract-ocr`）。

## 快速上手

```bash
adbkit --help
adbkit wireless devices                                    # 按硬件身份列出已连接设备
adbkit wireless remember --name phone --serial R5CT1234    # 给这台手机登记名称

adbkit --device phone screenshot shot.png
adbkit --device phone ui --package com.android.settings
adbkit --device phone ui-tap --package com.android.settings --text "显示"
printf '%s' '你好，世界' | adbkit --device phone ui-type --package com.example.app --focused

adbkit --device phone media-list --kind images --since 2026-09-29 --until 2026-09-30 --out photos.json
adbkit --device phone media-pull --manifest photos.json --ids all --destination ./originals

adbkit --device phone storage report --out report.json
adbkit --device phone storage junk-scan --out junk.json
adbkit --device phone shell getprop ro.product.model       # 其他命令原样交给 adb
```

在Python中：

```python
from android_adb_kit import AdbTarget, adb_binary, screen, ui
from android_adb_kit.resolver import resolve

binary = adb_binary()
phone = AdbTarget.from_profile(binary, resolve("profile:phone", binary=binary))
print(phone.identity())                                       # 已核验的硬件序列号
screen.screenshot(phone, "shot.png")
nodes = ui.snapshot(phone, "com.android.settings")
ui.tap(phone, "com.android.settings", text="显示")
```

MCP：运行`adbkit-mcp`并在客户端登记，见[docs/mcp-server.md](docs/mcp-server.md)。更多示例见[`examples/`](examples/)。

## 模块

| 模块 | 层 | 用途 | 额外依赖 |
|---|---|---|---|
| `android_adb_kit.transport` | 库 | `AdbTarget`、查找`adb`、环境变量、安全重试 | — |
| `android_adb_kit.registry` | 库 | 私有设备登记（名称 ↔ 硬件序列号） | — |
| `android_adb_kit.resolver` | 库 | 名称 → 一个已核验、已固定的transport | — |
| `android_adb_kit.wireless` | 库 | 配对、发现、连接、登记、设备清单 | — |
| `android_adb_kit.screen` | 库 | 校验截图 | 缩放/JPEG需Pillow |
| `android_adb_kit.ui` | 库 | 界面快照、精确选择与点击 | — |
| `android_adb_kit.text` | 库 | 单个输入框的校验写入 | `uiautomator2` |
| `android_adb_kit.media` | 库 | 清单、校验拉取、联系表 | 联系表需Pillow |
| `android_adb_kit.storage` | 库 | 报告、垃圾扫描、缓存/卸载、删除已归档媒体、保护策略 | — |
| `android_adb_kit.termux` | 库 | `run-as com.termux`命令与脚本 | 手机装Termux |
| `android_adb_kit.net` | 库 | 独立的只读网络探测脚本（在手机上运行） | — |
| `android_adb_kit.cli` | 应用 | `adbkit`命令 | — |
| `android_adb_kit.mcp_server` | 应用 | `adbkit-mcp` MCP服务 | `mcp` |
| `android_adb_kit.classic.*` | v0.1 | `tap_controller`、`device_controller`、`vision_controller`、`ime_controller`、`app_scanner`、`tap_calibrator`、`extended_verify`、`config_loader` | `vision` / `ui` |

使用说明（英文）：[设备与界面](docs/device-and-ui.md) · [无线ADB](docs/wireless-adb.md) ·
[媒体文件](docs/media-files.md) · [存储清理](docs/storage-cleanup.md) ·
[MCP服务](docs/mcp-server.md) · [故障排查](docs/troubleshooting.md)

## 配置

| 环境变量 | 含义 |
|---|---|
| `ADB_BIN` | 使用的`adb`程序 |
| `ADB_SERIAL` / `ANDROID_SERIAL` | 未给`--serial`/`--device`时的默认serial |
| `ADBKIT_CONFIG_DIR` | 配置目录（默认`~/.config/android-adb-kit`，Windows为`%APPDATA%\android-adb-kit`，遵循`XDG_CONFIG_HOME`） |
| `ADBKIT_DEVICES` | 设备登记文件（默认`<配置目录>/devices.json`） |
| `ADBKIT_STORAGE_POLICY` | 存储保护策略文件（默认`<配置目录>/storage-policy.json`，可不建） |
| `ADBKIT_CLASSIC_CONFIG` | 经典模块的配置文件（默认`./config.json`，参考`config.example.json`） |

## 安全边界

- **不隐式选设备。**没有`--serial`、`--device`或`ADB_SERIAL`时，设备命令拒绝执行（或交给`adb`，多设备时`adb`自己会报错）。登记名称永远不会退回到另一台手机。
- **不重放。**只有在到达ADB服务器之前就失败的主机查询会重试。超时或中断的设备命令一律报告为结果未知，请先自行核对设备。
- **秘密不进参数和日志。**配对码和`ui-type`的内容走标准输入，回执不回显；界面快照对输入框脱敏。
- **默认只读。** `report`、`junk-scan`、`media-list`、`ui`、`net`和`wireless`查询不改变手机。所有破坏性操作都要先预览，再加`--approve`（MCP为`approved=true`），执行前重新生成计划并与审阅时的计划比对。
- **受保护数据。**聊天应用（微信/QQ一族、WhatsApp、Telegram、Signal）和支付、银行类应用永不清缓存、卸载或删除；应用私有目录必须在应用内清理；放在临时目录里的本地副本不算归档。保护策略可配置（[storage-cleanup.md](docs/storage-cleanup.md#protection-policy)）。
- **不涉及。**不root、不绕过锁屏、不导出密钥库或应用数据库。经典v0.1模块拼接`adb` shell字符串并保持原有行为；处理不可信输入时请使用v0.2库层。

另见[SECURITY.md](SECURITY.md)。

## 项目结构

```
android-adb-automation-kit/
├── src/android_adb_kit/
│   ├── transport.py registry.py resolver.py wireless.py     # 目标与设备
│   ├── screen.py ui.py text.py                              # 屏幕与界面
│   ├── media.py storage.py                                  # 文件与存储
│   ├── termux.py net.py                                     # Termux 与网络探测
│   ├── cli.py mcp_server.py                                 # 应用层
│   └── classic/                                             # v0.1 模块
├── tests/            # 离线测试（假 adb，不需要真机）
├── docs/             # 使用说明
├── examples/
├── config.example.json   # 经典模块配置示例
└── pyproject.toml
```

## 开发

```bash
pip install -e ".[dev,mcp]"
pytest
```

测试完全离线：`adb`由替身或假脚本代替，测试环境会拒绝调用真实`adb`。见[CONTRIBUTING.md](CONTRIBUTING.md)。

## 项目状态

0.2.0版（2026年12月），这一版把代码分成库层和`adbkit`命令行与MCP服务。CI在Linux、macOS、Windows上用Python 3.10和3.12跑离线测试。更新记录见[CHANGELOG.md](CHANGELOG.md)。

## 开源协议

MIT
