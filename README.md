# WTMonitorTerminal · 战雷战术小地图终端

Windows 桌面战术面板，汇总 War Thunder 本地 `127.0.0.1:8111` 接口提供的地图、击杀文案与飞行仪表数据，支持地图标点和手机浏览器显示。

[Full English README](#english)

## 下载与启动

打开 [最新软件下载](https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest)，下载最新版的 Windows x64 ZIP。

1. 将整个 ZIP 解压到可写文件夹，保留 `_internal` 和 `licenses` 文件夹。
2. 双击 `WTMonitorTerminal.exe`，无需安装 Python。
3. 点击右上方「设置昵称」，填写自己的游戏昵称；之后可随时「修改昵称」。
4. 游戏运行且本地 8111 接口有数据时，程序自动读取。没有实时数据时可使用已缓存地图进行规划。

适用于 Windows x64。直接使用请下载 Release 附件中的 Windows x64 软件 ZIP。当前源码可从仓库主页克隆或下载。

已有便携版可点「检查更新」。v1.1.6 起支持在本机运行库匹配时使用轻量包，并可回退到完整程序更新包。

## 主要功能

- 鼠标移入列表即可滚动，滚到边缘后继续滚动侧栏。点击或用 Tab 选中滑块、下拉框后可用滚轮调值，指针移开即停止调值。
- 地图库搜索支持回车和 Esc，方案列表最多显示五行，可折叠标点与区域。底图和热力图的透明度可分开设置。

- 实时战术地图、轨迹、出生点和占领区显示。
- 陆战历史热力图可在「地图显示」或「地图库」中叠加，支持调整透明度、对比度和红蓝强度。
- 陆战剩余时间根据双方已识别名单和地图可见单位估算。
- 「诊断」可复制脱敏报告。终端打不开时，可查看 `logs` 文件夹中的日志，确认不含隐私信息后再分享。
- 空战实时地图支持中键设置终端火控点，显示水平距离和航迹角差。
- 地图缓存、地图库管理、人工命名和重复底图整理。
- 实战地图可按实际网格和距离固定裁切。地图库可预览已收录的任务范围。
- 地图坐标呼叫会闪烁提示，带方位的空袭呼叫会在地图边缘显示角度。
- 战斗提示可选择翻译非中文聊天。默认关闭，开启后待翻译文本会发送给所选服务。
- 地图标点、连线和路线规划，支持离线编辑。
- 标点方案可绑定同图的多个任务，也可复制分享码。导入时先选地图，再预览点位与路线。
- 本局载具识别、敌友分组和击杀统计。本人并入「我方」，优先显示带战队前缀的名字。
- 可选高亮本局击毁过自己的玩家，持续到本局结束。
- 飞行仪表与两种姿态仪样式，包括飞机倾斜、地平线保持水平的样式。
- 手机浏览器只读显示地图和名单，同一局域网内使用。电脑和手机可以分别固定陆战图、固定空战图或跟随载具。手机显示默认关闭。

## 界面语言

从 v1.1.1 起，桌面终端和手机页面支持简体中文与英语。打开「面板设置 → 界面语言」，选择 `English` 后重启终端。地图库支持用中英文搜索公开地图，击杀流会自动识别受支持的中英文战斗消息。

## 数据与使用范围

程序只读取本地战术接口，不注入、不读取游戏内存、不修改游戏文件。可显示的信息取决于游戏接口实际提供的数据。

完整便携包使用空白昵称与默认配置，内置 229 张地图的底图、缩略图、可用的公开任务布局和 55 张历史热力图。首次使用后，个人地图、方案和界面偏好保存在程序目录的 `data` 中，昵称保存在 `config.yaml` 中。

手机显示需在程序中手动开启，并使用面板列出的局域网地址。

## 从源码运行

在 Windows PowerShell 中进入仓库目录，使用 Python 3.12 或更新版本。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

默认配置见 [config.example.yaml](config.example.yaml)。需要自定义时，将它复制为 config.yaml。昵称也可在程序内设置。程序运行后会将本地数据保存在 data 目录，实时地图来自游戏本地 8111 接口。预缓存地图库随 Windows 发布包提供。

从源码运行时，如需启用历史热力图，从 [v1.2.1 完整便携包](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.1/WTMonitorTerminal-v1.2.1-Windows-x64.zip) 取出 `_internal/heatmaps/heatmaps.zip`，放到源码目录下的 `data/heatmaps.zip`，保留 ZIP 原样。热力图由 WT-Heatmaps 提供，署名和 CC BY-NC-SA 4.0 许可见 [WT-Heatmaps.txt](assets/WT-Heatmaps.txt)。

如需构建 Windows 可执行文件，先在虚拟环境安装 PyInstaller，再运行打包.bat。

## 源码许可

WTMonitorTerminal 的自有源码采用 [PolyForm Noncommercial License 1.0.0](LICENSE)。可按协议为非商业目的使用、修改和再分发。商业使用需另行获得授权。第三方组件和游戏素材适用各自的许可或权利声明。

## 常见问题

**打开后没有实时数据？**

确认游戏正在运行、本地 8111 接口可访问，并等待进入有数据的场景。敌友识别还需先设置本人游戏昵称。

**Windows 提示未知发布者？**

当前版本没有受信任的代码签名证书，下载或首次运行时可能出现系统提示。可将 ZIP 的 SHA-256 与 Release 提供的校验文件比对，确认下载文件一致；校验值不等同于安全认证。

**反馈问题时提供什么？**

请提供软件版本、复现步骤、预期结果和截图。分享配置或截图前，先检查是否包含自己的昵称、局域网地址或其他个人信息。

随包第三方组件许可保存在 `licenses` 目录，请保留该目录。

## 致谢

WTMonitorTerminal 由 Fish-Fy 开发和维护。感谢 [OpenAI Codex](https://github.com/codex) 协助功能实现、问题排查和测试。

感谢 **Maxim Zhuchkov（@maxsupermanhd）** 开发 WT-Heatmaps 并提供历史热力图。图像 © 2026 Flexcoral，转换为无损 WebP 后按 CC BY-NC-SA 4.0 分发。[作者](https://github.com/maxsupermanhd) · [WT-Heatmaps 项目](https://github.com/maxsupermanhd/wt-heatmaps) · [原始数据](https://thunder.nanachi.party/about#renders) · [许可条款](https://creativecommons.org/licenses/by-nc-sa/4.0/)

## English

WTMonitorTerminal is a Windows desktop tactical panel for War Thunder. It brings together map data, kill notifications, and flight instrument readings from the game's local interface at `127.0.0.1:8111`. You can place markers on the map and view the panel in a phone browser.

### Download and launch

Download the latest Windows x64 ZIP. [Latest release](https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest)

1. Extract the entire ZIP to a writable folder. Keep the `_internal` and `licenses` folders.
2. Double-click `WTMonitorTerminal.exe`. The package runs without a separate Python installation.
3. Select **Set nickname** at the top right and enter your in-game nickname. You can change it later with **Edit nickname**.
4. While War Thunder is running, the terminal automatically reads any data available through the local interface on port 8111. You can use cached maps for planning when live data is unavailable.

WTMonitorTerminal supports Windows x64. Use the Windows x64 ZIP attached to the release to run the packaged application. Clone or download the current source from the repository home page.

Existing portable installations can use Check for Updates. Starting with v1.1.6, the updater can reuse matching runtime files for a lightweight update and fall back to the full program update.

### Main features

- Live tactical map with movement trails, spawn points, and capture zones.
- Scroll lists under the pointer. At the edge of a list, scrolling continues in the sidebar. Click or Tab into a control to adjust its value with the wheel. Moving away stops wheel edits.
- The base map and heatmap have independent opacity settings.
- Historical ground battle heatmaps with opacity, contrast, and red and blue intensity controls in Map Display and Map Library.
- Ground battle time estimates based on the detected rosters and units visible on the map.
- Diagnostics can copy a redacted report. If the app cannot open, check the logs in the `logs` folder and share them after confirming they contain no private information.
- Middle-click the live air map to place a terminal fire-control marker with distance and ground-track deviation.
- Map caching and library management, including manual map naming and duplicate map cleanup.
- Fixed Crop uses the live map's grid and distance scale. The map library can preview known mission boundaries.
- Grid callouts flash on the map, and air raid callouts with a bearing display the direction at the map edge.
- Optional Chinese translation of non-Chinese chat. When enabled, text selected for translation is sent to the chosen provider.
- Map markers, links, and route planning, with offline editing.
- Bind a marker plan to multiple missions on the same map, or copy a share code. When importing, select the map first, then preview the markers and routes.
- In-match vehicle identification, friendly and enemy grouping, and kill counts. Your own entry appears under **Allies**, using your squadron tag when available.
- Optional highlighting for players who destroyed you. The highlight lasts until the end of the match.
- Flight instruments and two attitude indicator styles, including one in which the aircraft tilts while the horizon stays level.
- A read-only map and roster in a phone browser on the same local network. PC and phone can independently stay on the ground map, stay on the air map, or follow the vehicle. Phone display is off by default.

### Interface language

Starting with v1.1.1, the desktop terminal and phone view support Simplified Chinese and English. Open **Panel settings → Interface language** (**面板设置 → 界面语言** in Chinese), select **English**, and restart the terminal. You can search the map library for public maps by their Chinese or English names. The kill feed automatically recognizes supported combat messages in both languages.

### Data and usage

The terminal runs externally and reads game data only through the local tactical interface. It does not inject code into the game, read game memory, or modify game files. The information it can display depends on what the game exposes through that interface.

The full portable package ships with a blank nickname and default settings. It includes 229 maps with base images, thumbnails, and available public mission layouts, along with 55 historical heatmaps. After first use, the terminal stores personal maps, plans, and interface preferences in the program folder's `data` directory. It stores your nickname in `config.yaml`.

To use the phone view, enable it in the terminal and open the local network address shown in the panel.

### Run from source

Open PowerShell in the repository directory and use Python 3.12 or later.

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

See [config.example.yaml](config.example.yaml) for defaults. Copy it to config.yaml to customize settings, or set your nickname in the app. The app stores local data under data and reads live maps from the game's local interface on port 8111. The pre-cached map library ships with the Windows release.

To enable historical heatmaps when running from source, copy `_internal/heatmaps/heatmaps.zip` from the [v1.2.1 full portable package](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.1/WTMonitorTerminal-v1.2.1-Windows-x64.zip) to `data/heatmaps.zip` in the source directory. Keep the inner ZIP intact. See [WT-Heatmaps.txt](assets/WT-Heatmaps.txt) for attribution and the CC BY-NC-SA 4.0 license.

To build the Windows executable, install PyInstaller in the virtual environment and run 打包.bat.

### Source code license

The original WTMonitorTerminal source code is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE) for noncommercial use, modification, and redistribution under its terms. Commercial use requires separate permission. Third-party components and game assets are subject to their respective licenses or rights notices.

### Frequently asked questions

**Why is there no live data after I open the terminal?**

Make sure War Thunder is running and the local interface on port 8111 is reachable. Then enter a game session that provides live data. Set your in-game nickname to enable friendly and enemy identification.

**Why does Windows show an unknown publisher warning?**

The current version uses no trusted code-signing certificate, so Windows may show a prompt during download or on first launch. Compare the ZIP's SHA-256 hash with the checksum file attached to the release to confirm that the files match. A matching checksum verifies the file's integrity. Code-signing trust is separate.

**What should I include in a bug report?**

Include your software version, steps to reproduce the issue, the expected result, and screenshots. Before sharing settings or screenshots, check for your in-game nickname, local network addresses, and any other personal information.

Keep the `licenses` directory, which contains the licenses for the third-party components shipped with the program.

### Acknowledgments

WTMonitorTerminal is developed and maintained by Fish-Fy, with help from [OpenAI Codex](https://github.com/codex) on feature implementation, debugging, and testing.

Thanks to **Maxim Zhuchkov (@maxsupermanhd)** for creating WT-Heatmaps and providing the historical heatmaps. The images are © 2026 Flexcoral and are distributed as lossless WebP under CC BY-NC-SA 4.0. [Author](https://github.com/maxsupermanhd) · [WT-Heatmaps project](https://github.com/maxsupermanhd/wt-heatmaps) · [Original renders](https://thunder.nanachi.party/about#renders) · [License](https://creativecommons.org/licenses/by-nc-sa/4.0/)
