<h1 align="center">WTMonitorTerminal · 战雷战术小地图终端</h1>

<p align="center">
  把《战争雷霆》的小地图搬到手机上，飞行时看航向和距离，打完再用历史回放研究路线。
</p>

<p align="center">
  <a href="https://github.com/Fish-Fy/WTmonitorTerminal/releases/latest"><strong>下载 Windows x64 便携版</strong></a> ·
  <a href="#主要功能">主要功能</a> ·
  <a href="#常见问题">常见问题</a> ·
  <a href="#交流与反馈">QQ 交流群 572188239</a> ·
  <a href="#english">English</a>
</p>

![手机地图、回放分析与空战指引概览](docs/guide/cover.png)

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

[查看 v1.2.5 地图更新说明](docs/RELEASE-v1.2.5.md)

[回放分析](#回放分析) · [战术方案](#离线标点与方案分享) · [手机地图](#手机地图) · [空战导航](#空战导航) · [空地自适应](#空地自适应) · [分房统计](#分房统计)

### 回放分析

**每次经过同一个路口都挨一炮，该先看哪边？** 以废弃工厂为例，打开「地图库 → 废弃工厂 → 回放分析」，在「第三方热力图」上用鼠标左键框住路口，松开就能看到交战连线。

![废弃工厂中框选路口，查看阵亡位置与攻击者之间的连线](docs/guide/replay.png)

| 想弄清什么 | 选择 | 怎么看图 |
| --- | --- | --- |
| 经过这里时，炮弹通常从哪儿来？ | 阵亡来源 | 从框内的蓝色方块沿线找到攻击者所在的红圈。 |
| 如果在这里架炮，通常能打到哪儿？ | 击杀目标 | 从框内的红圈沿线找到目标所在的蓝色方块。 |

悬停在连线上可以单独看一场交战。试着只看同一出生侧的开局几分钟，再按权重（BR）和载具筛选，看看主要威胁方向有没有变化。出生侧由路线推断，时间轴截至最后一次交战。

v1.2.5 内置 **4,006 场陆战历史回放**，覆盖 **56 张地图、277 个任务布局、244,838 条交战记录**。框选统计来自匿名回放，第三方热力图提供背景参考。两者都不会显示当前对局的隐藏敌人。

<details>
<summary>更新后仍然看见旧数据？</summary>

终端优先读取自定义的 <code>data/replays.zip</code>。把它改名备份后重新进入回放分析，即可使用内置统计。这里不能直接导入游戏原始回放文件。

</details>

### 实时地图与历史热力图

| 想看什么 | 在终端里怎么做 |
| --- | --- |
| 当前战区 | 地图随对局自动切换，显示单位轨迹、出生点和占领区。首次使用默认勾选「固定裁切」，收到网格后按战区范围显示，靠近边缘时平移。切换「跟随玩家」可持续居中。升级保留已保存的选择。 |
| 队友呼叫的位置 | 坐标呼叫会在对应网格闪烁。空袭呼叫带有方位时，地图边缘会显示角度。 |
| 陆战出生点亮区 | 同阵营重叠区域会合并显示。拖动地图时，斜纹跟随地图移动。部分边界为估算值。 |
| 历史活动分布 | 在「地图显示」或「地图库」里开启热力图。底图和热力图可分别调整透明度，还能调节对比度及红、蓝两色的强度。 |

完整便携包内置 **231 张地图**和 **55 张陆战历史热力图**。在「地图库」用中文或英文搜地图，可预览已收录的任务范围、给地图改名、修改分类或合并重复底图。历史热力图来自 [WT-Heatmaps](https://github.com/maxsupermanhd/wt-heatmaps)，只有收录的地图可以叠加。

### 离线标点与方案分享

同一张地图可以保存多套方案。例如，把常用集合点单独存成一套，再叠加不同任务的路线。下次进入这张地图时，终端会尝试恢复上次手选的方案和叠加项。

1. **绘制**　从地图库选图，右键地图空白处添加标点或绘制区域。按住 `Shift` 并左键点击空白处可快速加点，选中标点后再按 `Shift` 点击另一点即可连线。拖动标点时，连线随之更新。
2. **绑定任务**　在同一张地图上勾选一个或多个任务共用方案。取消全部勾选后，这套方案适用于该地图的所有任务。
3. **分享给队友**　点击「复制分享码」。队友先选同一张地图，再点「导入分享码」预览并确认。分享码包含标点、连线和区域，地图、任务绑定、标签和备注留在本地。

例如，在「波兰」给北侧绕行路线标上转弯点，再给狙击点画出射界。调节扇形的朝向、角度和距离，可以标出需要留意的方向。实际视野还要考虑地形和掩体。

<img src="docs/guide/plan.png" width="520" alt="波兰北侧绕行路线和狙击扇形示例">

批量分享时，用 <kbd>Ctrl+Shift+E</kbd> 筛选导出，队友用 <kbd>Ctrl+Shift+I</kbd> 预览并导入。完整方案会保留任务绑定、标签和备注，分享前请检查私人内容。

### 手机地图

**电脑放大看街角，手机看整张图。** 将电脑和手机接入同一局域网，在电脑端开启「手机显示」（默认关闭），用手机扫码或在浏览器打开面板中的地址。手机端只读，无需安装应用。

| 手机视角 | 适合什么时候用 |
| --- | --- |
| 镜像 | 想同步查看电脑视口和飞行仪表。 |
| 全图 | 电脑放大局部时，仍想看到其他占领区和队友的位置。 |
| 跟随玩家 | 开车时让地图跟着自己走。单指拖动可暂停，点「恢复跟随」回到自己。 |

<img src="docs/guide/phone.png" width="580" alt="手机浏览器中镜像、全图和跟随玩家三种视角">

镜像默认经典铺满，拖动可查看裁掉的边缘。全图默认完整显示，可在「⋯」里分别调整。隐藏名单后，轻触地图可唤出操作栏，闲置 4 秒后自动收起。

支持横屏、全屏、双指缩放和断线重连。网络不稳时，在「⋯」中把「高清」切到「流畅」。电脑和手机可分别选图，例如电脑随飞机切到空战图，手机固定显示陆战图。

<details>
<summary>只想查地图？在小黑盒小程序工坊搜索「战雷战术地图」</summary>

小程序可独立浏览地图、查看历史热力图和交战连线、编辑战术方案。无需连接电脑。需要查看当前对局时，请使用上面的手机浏览器方式。

<img src="docs/guide/heybox.png" width="480" alt="小黑盒战雷战术地图的回放分析和方案编辑">

</details>

### 空战导航

**选中轰炸目标。** 驾驶飞机时，在终端实时地图上用中键点选轰炸战区或机场。想指定旁边的空地，按住 <kbd>Shift</kbd> 再点中键即可跳过吸附。根据水平距离和左右偏角修正航向，偏差不超过 1° 时会提示「已对准」。

**返航时对正跑道。** 选中友方机场后，先跟着指引飞向进场点，再朝跑道入口调整方向。指引只提供水平方向，高度、速度和下滑角需自行判断。

| 对准轰炸战区 | 返航进场 |
| --- | --- |
| ![目标距离与对准提示模拟演示](docs/guide/target.png) | ![进场点与跑道入口模拟演示](docs/guide/return.png) |

在「地图显示」里可以分别开启自动导航和全局快捷键，**两项默认关闭**。终端只切换自己的标记，不控制飞机、不投弹，也不会改动游戏内指定点。

| 默认快捷键 | Alt + 1 | Alt + 2 | Alt + 3 | Alt + 4 |
| --- | --- | --- | --- | --- |
| 操作 | 轰炸战区 | 敌方机场 | 友方机场 | 清除标记 |

首次选择最近目标，再按可循环切换。也可以自定义按键或指定目标编号。开启自动切换后，接近攻击目标可转向友方机场，接近跑道后可再选下一目标。切换依据是水平距离，终端无法确认是否已投弹或完成补给。目标消失后也可自动换点。

<details>
<summary>起飞前查看空战任务、候选轰炸区和飞行仪表</summary>

在「地图库 → 空战」按模式和 BR 筛选 **355 条任务、799 套布局预览**，查看机场、跑道、空中出生点和候选轰炸区。预览档位不能确定当前服务器的匹配范围。实战中的战区补刷时间为估算值，候选位置不参与自动选点。

「飞行仪表」提供两种姿态仪，其中一种保持地平线水平，让飞机图标随姿态倾斜。缺少地平仪读数时会标注「≈估算」。

<img src="docs/guide/flight.png" width="580" alt="空战任务预览和两种姿态仪">

</details>

### 空地自适应

陆战历史换上飞机后，在「地图显示 → 战局地图」选择「空地自适应」。接近陆战区时，飞得越快，地图越早开始放大。飞离后恢复空域全图，友方机场出屏时，地图边缘会提示方向和距离。

<img src="docs/guide/adaptive.gif" width="480" alt="从空域全图逐渐放大到陆战区的模拟演示">

电脑和手机镜像可分别设置。本局需要载入空、陆两张图，缺图时可在游戏里切换一次地图。手动缩放或拖图后，在「视角」中点「恢复空地自适应」。

### 分房统计

**最近到底当了几次壮丁？** 点击昵称下方的「分房统计」，按载具、国家、权重、日期、空陆战和街机或历史模式筛选。试着固定同一辆车和同一种模式，再比较不同时间段的分房比例。

与全场已识别的最高 BR 相比，持平、低一档、低两档、低三档及以上分别计为大班长、小班长、小壮丁、大壮丁。载具识别不全时结果可能有偏差，尤其是空战街机。带星号的模式由终端推定，右键该局可更正并重算。

### 本局载具识别与战斗提示

- **本局名单**　终端从中英文战斗消息中识别玩家和载具，按敌我分组并统计击杀。自己列在「我方」，有战队前缀时优先显示完整昵称。可高亮本局击毁过你的玩家，直到对局结束。
- **阵营识别**　默认关闭。开启后，终端会根据载具系别推断阵营未知的玩家归属。如果检测到使用同系载具的真人玩家之间发生击杀，终端会撤回这类推断，本局内停用该功能。
- **战斗提示**　可显示连杀、附近队友阵亡和交战车型。连杀只统计真人玩家击杀。在「面板设置 → 战斗提示 → 弹窗位置与大小」选择显示器、调整位置，输入 **50%–200%** 的缩放比例即可实时预览。
- **陆战剩余时间**　终端结合已识别的双方名单和地图可见单位估算剩余时间。名单不完整时，估算会有偏差。
- **聊天翻译**　可将非中文聊天翻译为中文。默认关闭，开启后待翻译文本会发送给你选择的翻译服务。
- **玩家评分**　默认关闭。开启后会将已识别的玩家昵称发送给 ThunderSkill 查询战绩。

<img src="docs/guide/alerts.png" width="540" alt="连杀、附近队友阵亡和交战方向提示示例">

## 常见问题

**进入对局后没有实时数据怎么办？**

确认游戏正在运行，浏览器能打开 [本机 8111 接口](http://127.0.0.1:8111/)，再点顶栏「刷新重连」。已出击后若持续只有底图、没有出生点和玩家位置，电脑和手机会提示重启战雷客户端。数据恢复后提示自动消失。如果地图已显示但敌我分组不准确，请核对右上角的游戏昵称。终端只读取本地战术接口，不注入游戏、不读取游戏内存、不修改游戏文件。能显示的信息取决于游戏接口提供的数据。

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

从源码运行时，如需启用历史热力图，从 [v1.2.5 完整便携包](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.5/WTMonitorTerminal-v1.2.5-Windows-x64.zip) 取出 `_internal/heatmaps/heatmaps.zip`，放到源码目录下的 `data/heatmaps.zip`，保留 ZIP 原样。热力图由 WT-Heatmaps 提供，署名和 CC BY-NC-SA 4.0 许可见 [WT-Heatmaps.txt](assets/WT-Heatmaps.txt)。

Linux 源码用户可按需安装 X11 的 `python-xlib` 或 Wayland 的 `dbus-next`。后台快捷键需要桌面支持，未获得支持时仅窗口内生效。

如需构建 Windows 可执行文件，先在虚拟环境安装 PyInstaller，再运行 `打包.bat`。维护者的 `tools/build_share.py` 还需要 `release/WTMonitorTerminal-v1.2.3-Windows-x64.zip` 作为公开地图基准，以及上面提到的 v1.2.5 回放统计。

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

[Replay screenshots](#回放分析) · [Phone views](#手机地图) · [Flight guidance](#空战导航) · [Adaptive map demo](#空地自适应) · [BR history](#分房统计)

[Read the v1.2.5 release notes](docs/RELEASE-v1.2.5.md)

- Adaptive maps in Ground RB, independent phone views, mission previews by BR and local BR history.
- Optional hotkeys and navigation switch terminal markers only. Optional ratings send identified nicknames to ThunderSkill. All three options are off by default.
- Select engagements on historical heatmaps, draw firing sectors and import or export plans in batches.

Middle-click a bombing zone or airfield to see horizontal distance and heading guidance. Shift + middle-click skips snapping. With global hotkeys enabled, Alt + 1 through 4 select a bombing zone, enemy airfield, friendly airfield, or clear the marker, respectively. Return guidance points to the approach fix first and then the runway threshold. You control altitude, speed and weapon release throughout.

#### Live map and historical heatmaps

| View | What you can do |
| --- | --- |
| Battle map | See movement trails, spawn points, and capture zones. **Fixed crop** is on by default for new installations. It frames the battle area once the grid loads and pans near the edges. Choose **Follow player** to stay centered. Updates preserve saved preferences. |
| Callouts | Grid squares flash when called out. Air raid calls with a bearing show the angle at the edge of the map. |
| Ground spawn detection zones | Overlapping zones on the same side appear as one area. Hatching moves with the map as you pan. Some boundaries are estimates. |
| Historical activity | Enable the heatmap in **Map display** or **Map library**. Adjust base map and heatmap opacity separately, then tune contrast and the intensity of each color. |

Select a map and open Replay Analysis to explore 244,838 engagements from 4,006 anonymized battles across 56 maps and 277 missions. Drag over an area to see both ends of engagements. Filter by spawn side, time, BR or vehicle. Spawn sides are inferred and the timeline ends at the last recorded engagement.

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

The PC and phone can each use **Follow vehicle**, **Use ground map**, **Use air map**, or **Adaptive map**. For example, keep the ground map on your phone while the desktop switches to the air map when you fly.

1. Connect both devices to the same local network and enable **Phone view** on the desktop. It is off by default.
2. Open the address shown in the panel in your phone browser. The read-only view shows the map, markers, trails, and roster. It supports panning, pinch-to-zoom, and automatic reconnection. Choose Mirror for the desktop viewport, Full map for an overview, or Follow player to track your vehicle independently. Mirror fills the screen by default. Drag to view cropped edges. Full map fits the whole map by default. The ⋯ menu remembers each setting. Hide the roster and tap the map to show controls for four seconds.

### Frequently asked questions

**Why is there no live data?**

With War Thunder running, check that the [local interface](http://127.0.0.1:8111/) opens in your browser, enter a battle, and select **Refresh / reconnect**. If you have spawned and live positions stay missing, the desktop and phone views suggest restarting War Thunder. The alert clears when data resumes. If the map loads but team identification looks wrong, check your nickname. The terminal only reads game data exposed by the local interface. It does not inject code, read game memory, or modify game files.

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

To enable historical heatmaps when running from source, copy `_internal/heatmaps/heatmaps.zip` from the [v1.2.5 full portable package](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.5/WTMonitorTerminal-v1.2.5-Windows-x64.zip) to `data/heatmaps.zip` in the source directory. Keep the inner ZIP intact. See [WT-Heatmaps.txt](assets/WT-Heatmaps.txt) for attribution and the CC BY-NC-SA 4.0 license.

On Linux, global hotkeys optionally use python-xlib on X11 or dbus-next and a supported portal on Wayland. Without desktop support, shortcuts work inside the window.

To build the Windows executable, install PyInstaller in the virtual environment and run `打包.bat`.

### Source code license

The original WTMonitorTerminal source code is licensed under the [PolyForm Noncommercial License 1.0.0](LICENSE) for noncommercial use, modification, and redistribution under its terms. Commercial use requires separate permission. Third-party components and game assets are subject to their respective licenses or rights notices.

Keep the `licenses` directory, which contains the licenses for the third-party components shipped with the program.

### Acknowledgments

WTMonitorTerminal is developed and maintained by Fish-Fy, with help from [OpenAI Codex](https://github.com/codex) on feature implementation, debugging, and testing.

Thanks to **Maxim Zhuchkov (@maxsupermanhd)** for creating WT-Heatmaps and providing the historical heatmaps. The images are © 2026 Flexcoral and are distributed as lossless WebP under CC BY-NC-SA 4.0. [Author](https://github.com/maxsupermanhd) · [WT-Heatmaps project](https://github.com/maxsupermanhd/wt-heatmaps) · [Original renders](https://thunder.nanachi.party/about#renders) · [License](https://creativecommons.org/licenses/by-nc-sa/4.0/)
