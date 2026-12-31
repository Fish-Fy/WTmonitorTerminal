<h1 align="center">WTMonitorTerminal · 战雷战术小地图终端</h1>

<p align="center">
  在副屏或手机上查看《战争雷霆》实时地图，离线标注路线，与队友分享方案。
</p>

<p align="center">
  <a href="https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest"><strong>下载 Windows x64 便携版</strong></a> ·
  <a href="#主要功能">主要功能</a> ·
  <a href="#常见问题">常见问题</a> ·
  <a href="#交流与反馈">QQ 交流群 572188239</a> ·
  <a href="#english">English</a>
</p>

## 下载与启动

| 使用场景 | 操作 |
| --- | --- |
| 首次使用、手动重装或旧版打不开 | 在[最新发布页](https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest)的 **Assets** 中选择完整便携包 `WTMonitorTerminal-vX.Y.Z-Windows-x64.zip` |
| 已有便携版 | 在终端内点击「检查更新」。程序会根据本机运行库选择轻量包或完整更新包 |

> [!IMPORTANT]
> **手动下载请选择完整便携包。** 文件名含 `Update` 的 ZIP 仅供程序自动更新使用。`Source code` 是源码，运行便携版无需安装 Python。

1. 将整个 ZIP 解压到可写文件夹，保留 `_internal` 和 `licenses` 目录，双击 `WTMonitorTerminal.exe`。
2. 点击右上角「设置昵称」，填写自己的游戏昵称，方便终端在名单中识别你和队友。
3. 进入对局后，终端自动读取游戏本地接口 `127.0.0.1:8111`。想先熟悉地图，可以直接打开「地图库」离线标点。

## 主要功能

[查看 v1.2.4 新年更新说明](docs/RELEASE-v1.2.4.md)

- 「地图显示 → 战局地图」可选空地自适应。陆战历史驾驶飞机时，接近陆战区逐渐放大，飞离后恢复全图。本局需载入空陆两张地图。
- 火控自动导航和全局快捷键默认关闭，只切换终端标记。开启后用 Alt+1 至 Alt+4 选择战区、敌场、友场和清除标记。Shift + 中键精确选点。
- 手机支持镜像、全图、独立跟车及高清和流畅画质切换。空战地图库支持按模式和 BR 查看任务预览。
- 点击昵称下方的「分房统计」查看按已识别载具估算的个人历史。联网评分默认关闭，开启后向 ThunderSkill 查询本局已识别的昵称。
- 在第三方热力图上框选可查看交战来源。狙击点可设置射向扇形，Ctrl+Shift+I 批量导入方案，Ctrl+Shift+E 筛选导出。

### 实时地图与历史热力图

| 想看什么 | 在终端里怎么做 |
| --- | --- |
| 当前战区 | 地图随对局自动切换，显示单位轨迹、出生点和占领区。开启「跟随玩家」让视野跟着自己移动，或用「固定裁切」按实际网格和距离查看战区。 |
| 队友呼叫的位置 | 坐标呼叫会在对应网格闪烁。空袭呼叫带有方位时，地图边缘会显示角度。 |
| 陆战出生点亮区 | 同阵营重叠区域会合并显示。拖动地图时，斜纹跟随地图移动。部分边界为估算值。 |
| 历史活动分布 | 在「地图显示」或「地图库」里开启热力图。底图和热力图可分别调整透明度，还能调节对比度及红、蓝两色的强度。 |

在地图库选中地图，切换到「回放分析」，即可查看 56 张地图、277 个任务中的 4,006 场匿名对局。红圆标出击杀位置，蓝方块标出阵亡位置。框选区域可查看交战双方，支持按出生侧、时间、BR 和载具筛选。出生侧根据路线推断，时间轴到最后一次交战为止。

完整便携包内置 **231 张地图**和 **55 张陆战历史热力图**。在「地图库」用中文或英文搜地图，可预览已收录的任务范围、给地图改名、修改分类或合并重复底图。历史热力图来自 [WT-Heatmaps](https://github.com/maxsupermanhd/wt-heatmaps)，只有收录的地图可以叠加。

### 离线标点与方案分享

同一张地图可以保存多套方案。例如，把常用集合点单独存成一套，再叠加不同任务的路线。下次进入这张地图时，终端会尝试恢复上次手选的方案和叠加项。

1. **绘制**　从地图库选图，右键地图空白处添加标点或绘制区域。按住 `Shift` 并左键点击空白处可快速加点，选中标点后再按 `Shift` 点击另一点即可连线。拖动标点时，连线随之更新。
2. **绑定任务**　在同一张地图上勾选一个或多个任务共用方案。取消全部勾选后，这套方案适用于该地图的所有任务。
3. **分享给队友**　点击「复制分享码」。队友先选同一张地图，再点「导入分享码」预览并确认。分享码包含标点、连线和区域，地图、任务绑定、标签和备注留在本地。

### 本局载具识别与战斗提示

- **本局名单**　终端从中英文战斗消息中识别玩家和载具，按敌我分组并统计击杀。自己列在「我方」，有战队前缀时优先显示完整昵称。可高亮本局击毁过你的玩家，直到对局结束。
- **阵营识别**　默认关闭。开启后，终端会根据载具系别推断阵营未知的玩家归属。如果检测到使用同系载具的真人玩家之间发生击杀，终端会撤回这类推断，本局内停用该功能。
- **战斗提示**　可显示连杀、附近队友阵亡和交战车型。连杀只统计真人玩家击杀。在「面板设置 → 战斗提示 → 弹窗位置与大小」选择显示器、调整位置，输入 **50%–200%** 的缩放比例即可实时预览。
- **陆战剩余时间**　终端结合已识别的双方名单和地图可见单位估算剩余时间。名单不完整时，估算会有偏差。
- **聊天翻译**　可将非中文聊天翻译为中文。默认关闭，开启后待翻译文本会发送给你选择的翻译服务。

### 飞行仪表与手机副屏

「载具状态显示」提供两种姿态仪样式，其中一种让地平线保持水平、飞机图标随姿态倾斜。缺少地平仪读数时，推算出的姿态会标注「≈估算」。空战实时地图支持用鼠标中键设置终端火控点，显示水平距离和航迹角差。

**电脑看空战图，手机保留陆战图。** 电脑和手机可分别选择「固定陆战地图」「固定空战地图」或「跟随载具」。例如，切换到飞机后，电脑可以跟随载具切图，手机仍显示地面队友的位置。

1. 将手机和电脑接入同一局域网，在终端开启「手机显示」（默认关闭）。
2. 用手机浏览器打开面板列出的局域网地址，即可只读查看地图、标点、轨迹和载具名单。支持拖动、双指缩放和断线自动重连。

## 常见问题

**进入对局后没有实时数据怎么办？**

确认游戏正在运行，浏览器能打开 [本机 8111 接口](http://127.0.0.1:8111/)，再点顶栏「刷新重连」。如果地图已显示但敌我分组不准确，请核对右上角的游戏昵称。终端只读取本地战术接口，不注入游戏、不读取游戏内存、不修改游戏文件。能显示的信息取决于游戏接口提供的数据。

**如何切换界面语言？**

桌面和手机页面支持简体中文与英语。在「面板设置 → 界面语言」选择语言后重启终端。

**如何用滚轮调整侧栏选项？**

鼠标移到列表上即可滚动，到达边缘后继续滚动会带动侧栏。点击或用 `Tab` 选中滑块、下拉框后可用滚轮调值，移开鼠标即可停止调值。

**换电脑前要备份什么？**

备份程序目录里的 `data` 文件夹（个人地图、方案、界面偏好）和 `config.yaml`（包括游戏昵称）。完整便携包使用空白昵称和默认配置。

**Windows 为什么提示未知发布者？**

当前版本没有受信任的代码签名证书。可将 ZIP 的 SHA-256 与发布页同名的 `.sha256` 文件比对，确认下载文件是否一致。

## 交流与反馈

- **QQ 交流群**　`572188239`　打开 QQ 搜索群号，反馈问题、许愿功能、交流使用技巧、分享地图方案。
- **[GitHub Issues](https://github.com/Fish-Fy/WTmonitorTerminal/issues)**　反馈问题时请附上终端版本、复现步骤、预期结果和实际表现。地图问题请补充地图名、任务类型和截图。
- **诊断报告**　点击「诊断 → 复制诊断报告」可取得脱敏报告。程序打不开时可查看 `logs` 目录。分享前请检查截图和日志中的昵称、局域网地址等个人信息。

## 从源码运行

在 Windows PowerShell 中进入仓库目录，使用 Python 3.12 或更新版本。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

默认配置见 [config.example.yaml](config.example.yaml)。需要自定义时，将它复制为 `config.yaml`。预缓存地图库随 Windows 发布包提供。

从源码运行或打包公开版时，请从完整便携包复制 `_internal/assets/replays.zip` 到 `assets/replays.zip`，并将 `data/maps` 复制到空白数据目录用于查看底图。

从源码运行时，如需启用历史热力图，从 [v1.2.4 完整便携包](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.4/WTMonitorTerminal-v1.2.4-Windows-x64.zip) 取出 `_internal/heatmaps/heatmaps.zip`，放到源码目录下的 `data/heatmaps.zip`，保留 ZIP 原样。热力图由 WT-Heatmaps 提供，署名和 CC BY-NC-SA 4.0 许可见 [WT-Heatmaps.txt](assets/WT-Heatmaps.txt)。

Linux 源码用户可按需安装 X11 的 `python-xlib` 或 Wayland 的 `dbus-next`。后台快捷键需要桌面支持，未获得支持时仅窗口内生效。

如需构建 Windows 可执行文件，先在虚拟环境安装 PyInstaller，再运行 `打包.bat`。维护者的 `tools/build_share.py` 还需要 `release/WTMonitorTerminal-v1.2.3-Windows-x64.zip` 作为公开地图基准，以及上面提到的 v1.2.4 回放统计。

## 源码许可

WTMonitorTerminal 的自有源码采用 [PolyForm Noncommercial License 1.0.0](LICENSE)。可按协议为非商业目的使用、修改和再分发。商业使用需另行获得授权。第三方组件和游戏素材适用各自的许可或权利声明。

随包第三方组件的许可保存在 `licenses` 目录，请保留该目录。

## 致谢

WTMonitorTerminal 由 Fish-Fy 开发和维护。感谢 [OpenAI Codex](https://github.com/codex) 协助功能实现、问题排查和测试。

感谢 **Maxim Zhuchkov（@maxsupermanhd）** 开发 WT-Heatmaps 并提供历史热力图。图像 © 2026 Flexcoral，转换为无损 WebP 后按 CC BY-NC-SA 4.0 分发。[作者](https://github.com/maxsupermanhd) · [WT-Heatmaps 项目](https://github.com/maxsupermanhd/wt-heatmaps) · [原始数据](https://thunder.nanachi.party/about#renders) · [许可条款](https://creativecommons.org/licenses/by-nc-sa/4.0/)

---

## English

WTMonitorTerminal brings War Thunder’s live map and battle roster to a second monitor or phone. You can also open a cached map offline, draw routes, and share plans with teammates.

[Download for Windows x64](https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest) · [Features](#main-features) · [Community and feedback](#community-and-feedback) · [简体中文](#下载与启动)

### Download and launch

> [!IMPORTANT]
> For a first install or a manual reinstall, open **Assets** on the [latest release](https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest) and choose the **full portable ZIP**, `WTMonitorTerminal-vX.Y.Z-Windows-x64.zip`. Files with `Update` in the name are for the built-in updater. The portable app includes its own Python runtime.

1. Extract the entire ZIP to a writable folder. Keep `_internal` and `licenses` alongside `WTMonitorTerminal.exe`, then double-click the executable.
2. Select **Set nickname** at the top right and enter your in-game name so the terminal can identify you in the roster.
3. Enter a battle to load live data from `127.0.0.1:8111`, or open **Map library** to plan offline.

Already using the portable app? Select **Check for updates**. The updater can reuse matching runtime files for a smaller download and fall back to the full update package.

### Main features

[Read the v1.2.4 release notes](docs/RELEASE-v1.2.4.md)

- Adaptive maps in Ground RB, independent phone views, mission previews by BR and local BR history.
- Optional hotkeys and navigation switch terminal markers only. Optional ratings send identified nicknames to ThunderSkill. All three options are off by default.
- Select engagements on historical heatmaps, draw firing sectors and import or export plans in batches.

#### Live map and historical heatmaps

| View | What you can do |
| --- | --- |
| Battle map | See movement trails, spawn points, and capture zones. Choose **Follow player** to keep yourself in view or **Fixed crop** to frame the battlefield using its grid and distance scale. |
| Callouts | Grid squares flash when called out. Air raid calls with a bearing show the angle at the edge of the map. |
| Ground spawn detection zones | Overlapping zones on the same side appear as one area. Hatching moves with the map as you pan. Some boundaries are estimates. |
| Historical activity | Enable the heatmap in **Map display** or **Map library**. Adjust base map and heatmap opacity separately, then tune contrast and the intensity of each color. |

Select a map and open Replay Analysis to explore 4,006 anonymized battles across 56 maps and 277 missions. Drag over an area to see both ends of engagements. Filter by spawn side, time, BR or vehicle. Spawn sides are inferred and the timeline ends at the last recorded engagement.

The portable package includes **231 maps** and **55 historical ground battle heatmaps** from [WT-Heatmaps](https://github.com/maxsupermanhd/wt-heatmaps). Search the library in English or Chinese, preview known mission boundaries, rename and categorize maps, or merge duplicate entries.

#### Offline plans and share codes

Keep several plans for one map. For example, save common meeting points in one plan and overlay the routes for a particular mission. When you return to the map, the terminal tries to restore your previous selection and overlays.

1. **Draw** · Right-click an empty area to add a marker or draw a zone. Hold `Shift` and click to add a marker quickly. Select a marker and `Shift`-click another to connect them. Links move with their endpoints.
2. **Choose missions** · Assign a plan to one or more missions on the same map. Clear all selections to make the plan available for every mission on that map.
3. **Share** · Select **Copy share code**. Your teammate can choose the same map, select **Import share code**, and check the preview before saving. Codes include markers, links, and zones. The map, mission assignments, labels, and notes stay local.

#### Battle roster and notifications

- **Battle Roster** uses supported English and Chinese combat messages to identify players and vehicles, group players by side, and count kills. Your entry appears under **Allies**, with your squadron tag when available. You can highlight players who knocked you out for the rest of the battle.
- **Nation assist** is off by default. It uses vehicle nations to infer unknown players’ sides. A kill between human players using vehicles of the same nation clears these inferences and disables the feature for the rest of the battle.
- **Combat Notifications** include kill streaks, nearby allied losses, and vehicle information. Only player kills count toward streaks. Under **Panel settings → Combat Notifications → Popup position and size**, choose a monitor, position the alerts, and enter a scale from **50% to 200%** with a live preview.
- **Ground battle time estimates** use the detected rosters and visible units. Incomplete rosters can affect the estimate.
- **Chat translation** can translate non-Chinese messages into Chinese. It is off by default. When enabled, it sends the selected text to your chosen translation provider.

#### Flight instruments and phone view

Choose either of two attitude indicators under **Flight instruments**. One keeps the horizon level while the aircraft symbol banks. When direct readings are unavailable, the panel labels estimated attitudes **EST**. Middle-click the live air map to place a terminal fire-control marker with horizontal distance and ground-track deviation.

The PC and phone can each use **Follow vehicle**, **Use ground map**, or **Use air map**. For example, keep the ground map on your phone while the desktop switches to the air map when you fly.

1. Connect both devices to the same local network and enable **Phone view** on the desktop. It is off by default.
2. Open the address shown in the panel in your phone browser. The read-only view shows the map, markers, trails, and roster. It supports panning, pinch-to-zoom, and automatic reconnection.

### Frequently asked questions

**Why is there no live data?**

With War Thunder running, check that the [local interface](http://127.0.0.1:8111/) opens in your browser, enter a battle, and select **Refresh / reconnect**. If the map loads but team identification looks wrong, check your nickname. The terminal only reads game data exposed by the local interface. It does not inject code, read game memory, or modify game files.

**How do I change the language?**

The desktop and phone views support Simplified Chinese and English. Open **面板设置 → 界面语言** (**Panel settings → Interface language**), choose **English**, and restart the terminal.

**How do I use the mouse wheel in the sidebar?**

Scroll over a list to move through it, then keep scrolling at its edge to move the sidebar. Click or `Tab` into a slider or dropdown to adjust it with the wheel. Move the pointer away to stop adjusting it.

**What should I back up?**

Keep the `data` folder for personal maps, plans, and preferences, plus `config.yaml` for your nickname and settings. The portable package ships with a blank nickname and default settings.

**Why does Windows show an unknown publisher warning?**

The current build has no trusted code-signing certificate. To verify download integrity, compare the ZIP’s SHA-256 hash with the matching `.sha256` file on the release page.

### Community and feedback

- **QQ group** · Search for `572188239` in QQ to discuss the app and exchange map plans.
- **[GitHub Issues](https://github.com/Fish-Fy/WTmonitorTerminal/issues)** · Include the version, steps to reproduce, and expected and actual results. For map issues, include the map name, mission type, and a screenshot.
- **Diagnostics** · Select **Diagnostics → Copy diagnostic report** for a redacted report. If the app cannot open, check the `logs` folder. Review screenshots and logs for nicknames, local addresses, and other personal details before sharing.

### Run from source

Open PowerShell in the repository directory and use Python 3.12 or later.

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

See [config.example.yaml](config.example.yaml) for defaults. Copy it to `config.yaml` to customize settings. The pre-cached map library ships with the Windows release.

For replay analysis and public builds, copy `_internal/assets/replays.zip` from the full portable package to `assets/replays.zip`. Copy `data/maps` to a fresh data directory for map backgrounds.

To enable historical heatmaps when running from source, copy `_internal/heatmaps/heatmaps.zip` from the [v1.2.4 full portable package](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.4/WTMonitorTerminal-v1.2.4-Windows-x64.zip) to `data/heatmaps.zip` in the source directory. Keep the inner ZIP intact. See [WT-Heatmaps.txt](assets/WT-Heatmaps.txt) for attribution and the CC BY-NC-SA 4.0 license.

On Linux, global hotkeys optionally use python-xlib on X11 or dbus-next and a supported portal on Wayland. Without desktop support, shortcuts work inside the window.

To build the Windows executable, install PyInstaller in the virtual environment and run `打包.bat`.

### Source code license

The original WTMonitorTerminal source code is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE) for noncommercial use, modification, and redistribution under its terms. Commercial use requires separate permission. Third-party components and game assets are subject to their respective licenses or rights notices.

Keep the `licenses` directory, which contains the licenses for the third-party components shipped with the program.

### Acknowledgments

WTMonitorTerminal is developed and maintained by Fish-Fy, with help from [OpenAI Codex](https://github.com/codex) on feature implementation, debugging, and testing.

Thanks to **Maxim Zhuchkov (@maxsupermanhd)** for creating WT-Heatmaps and providing the historical heatmaps. The images are © 2026 Flexcoral and are distributed as lossless WebP under CC BY-NC-SA 4.0. [Author](https://github.com/maxsupermanhd) · [WT-Heatmaps project](https://github.com/maxsupermanhd/wt-heatmaps) · [Original renders](https://thunder.nanachi.party/about#renders) · [License](https://creativecommons.org/licenses/by-nc-sa/4.0/)
