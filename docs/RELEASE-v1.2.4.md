> [!IMPORTANT]
> **首次使用或手动重装，请下载并完整解压 [v1.2.4 Windows x64 完整便携包](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.4/WTMonitorTerminal-v1.2.4-Windows-x64.zip)。** 已安装的用户可点击「检查更新」。文件名含 `Update` 的压缩包仅供程序自动更新使用。
>
> **For a new installation, download and extract the [full Windows x64 portable ZIP](https://github.com/Fish-Fy/WTmonitorTerminal/releases/download/v1.2.4/WTMonitorTerminal-v1.2.4-Windows-x64.zip).** Existing users can select **Check for Updates**. Both ZIPs with `Update` in the filename are for the built-in updater.

## 战雷战术终端 v1.2.4 · 新年更新

祝大家新年快乐！

### 📱 电脑看局部，手机看全图

现在手机可以在「镜像」「全图」「跟随玩家」之间切换。电脑放大看街角时，手机仍能看整张地图，也能单独跟车。镜像和全图在 1 倍时保留完整画面，支持横屏、全屏、双指缩放和双击放大。全图和跟随模式默认高清，最长边可达 2048 像素。网络吃紧时，在「⋯」中切到「流畅」。回到前台或断流后会自动重连。

### ✈️ 飞近陆战区，地图自动放大

在「地图显示 → 战局地图」选择「空地自适应」。陆战历史模式中，驾驶飞机接近陆战区时，地图会逐渐放大，地速越快，越早开始放大。飞离后恢复空战全图。最近的友方机场出屏时，地图边缘会提示方向和距离。

电脑和手机镜像可以分别设置。本局需要先载入空、陆两张地图，缺图时可在游戏里切换一次地图。手动缩放或拖图会暂停自适应，点击「视角 → 恢复空地自适应」即可继续。

### 🎯 火控标记支持自动切换和快捷键

在「地图显示」中，可分别开启「火控 · 自动导航」和「火控 · 快捷键」，两项默认关闭。开启相应选项后，接近攻击目标时可自动清除标记或切到友方机场，接近跑道时再选下一个攻击目标。目标消失后也可自动换点。支持自定义切换距离、目标类型和选择方式，还可显示战区和机场编号。距离按水平距离计算，终端只切换自己的标记，不会操纵飞机或投弹。

- 启用全局快捷键后，**Alt+1** 选轰炸战区，**Alt+2** 选敌方机场，**Alt+3** 选友方机场，**Alt+4** 清除标记。前三组按一次选最近，再按循环切换。
- **Shift + 鼠标中键** 可跳过吸附，精确指定地图位置。进阶和指定编号的快捷键默认留空，可按需绑定。

### 📊 最近到底当了几次壮丁？

点击昵称下方的「分房统计」，就能看到大班长、小班长、小壮丁和大壮丁各占多少。想知道哪辆车最容易进高权重房，还可以按载具、权重、国家、日期和模式筛选。可用本地回放头核对模式，也可右键更正。敌我名单按每人已识别的最高权重计一次。统计依据已观察到的载具估算，空战街机无法还原完整机组平均值。

### 🗺️ 起飞前先看机场和战区

地图库新增空战模式和六档权重筛选，收录 355 条任务、799 套布局预览。切换权重可查看机场、空中出生点及候选轰炸区。只有 12 条任务的匹配范围能对应到 2023 年公告，预览档位不能确定当前服务器轮换。

### 空战辅助功能增强

实战中可查看战区补刷时间估算，在地图显示设置中开启候选位置。友方机场附近的火控标记会先引导至进场点，再指向跑道入口。游戏指定点和中键火控点默认显示左右偏角，偏差不超过 1° 时提示「已对准」。进场引导只提供水平方向，跑道预览长度为示意。

### 🔥 4,006 场陆战回放，框一下就能看交战来源

常走的路口总挨打，炮弹多半从哪儿来？这次新增 2,000 场陆战回放，合计覆盖 56 张地图、277 个任务、244,838 条交战记录。

| 数据 | v1.2.3 | v1.2.4 |
| --- | ---: | ---: |
| 回放场次 | 2,006 | **4,006** |
| 交战记录 | 121,601 | **244,838** |
| 地图数量 | 55 | **56** |
| 任务数量 | 246 | **277** |

选中陆战地图后打开「回放分析」，切换到「第三方热力图」，拖框即可追溯阵亡来源或查看击杀目标。可查看载具交战统计和排行榜，悬停高亮单条交战连线。清除选框后恢复纯热力图。数据为离线历史样本，不能反映当前对局敌人位置。

原有 55 张第三方热力图保持不变。已有自定义 `data/replays.zip` 时优先读取该文件。想使用内置统计，可先将自定义文件改名备份，再重新进入回放分析。

### 📍 战术方案功能升级

- 新增狙击点射向扇形，可调整方向、角度和半径。
- 支持拖入 Markdown、JSON 和 TXT 清单，自动匹配地图并跳过重复方案。
- **Ctrl+Shift+I** 批量导入，**Ctrl+Shift+E** 筛选导出。

### 🛠️ 其他优化与修复

**地图显示**

- 修复重启后跟随玩家设置丢失的问题。手动拖图只暂停本局跟随，下局或重启后恢复。
- 坦克出生点靠近本人时自动淡化，战斗机、轰炸机和舰船使用独立图标。
- 优化横屏地图与侧栏布局、进入战局和切换地图时的加载性能，降低长时间轨迹绘制的开销。
- 升级时保留同名地图、个人配置和方案，补齐缺失的圣诞科隆地图。

**玩家评分**

- 区分无资料、未评级和查询失败，修复最高评级显示异常。新增战雷官网和 StatShark 手动查询入口。
- 联网评分默认关闭，开启后会向 ThunderSkill 发送已识别昵称进行查询，结果可能过时。

**更新与反馈**

- 新版提醒可点击查看日志。反馈窗口可一键复制群号。

**QQ 交流群 572188239**

## New Year update · v1.2.4

- **Adaptive air and ground maps.** In Ground RB, the map zooms in as your aircraft approaches the ground battle and returns to the full air map as you fly away. Faster aircraft start zooming in earlier. An edge indicator points to the nearest friendly airfield and shows its distance. Both maps must have loaded in the current battle. Desktop and phone mirror settings are independent.
- **Fire-control markers and shortcuts.** Automatic marker switching and global hotkeys are separate options, both off by default. Markers can switch between attack targets and friendly airfields based on horizontal distance, or change when a target disappears. The terminal does not fly the aircraft or release weapons. With hotkeys enabled, Alt+1/2/3 cycle through bombing zones, enemy airfields and friendly airfields respectively. Alt+4 clears the marker. Shift + middle-click places a precise marker without snapping. Advanced and numbered shortcuts start unassigned.

- **Phone display.** Mirror the desktop, view the whole map or follow your vehicle independently. Landscape and fullscreen views preserve the aspect ratio. Whole-map and follow views support up to 2048 pixels on the long edge. Switch to the lower-bandwidth setting in the menu if needed. The viewer reconnects automatically.
- **BR history.** Filter local history by mode, vehicle, BR, nation or date. Each player counts once at their highest observed BR. These figures are estimates, especially in Air Arcade where the complete lineup is unavailable.
- **Air missions.** Explore 355 missions and 799 layout previews by mode and BR. Only 12 missions have matching historical BR limits from a 2023 announcement. Previews do not establish the current rotation. Bombing target respawn times are estimates. Runway approach guidance is horizontal only.
- **Replay analysis.** The offline dataset now covers 4,006 ground battles, 56 maps, 277 missions and 244,838 engagements. Select an area on a heatmap to explore attack and death locations. A custom `data/replays.zip` takes priority over the built-in data. Rename it as a backup to use the new dataset.
- **Plans and maps.** Draw firing sectors, import plans in batches with Ctrl+Shift+I and export with Ctrl+Shift+E. Player follow resumes in the next battle. Nearby tank spawn icons fade. Updates add missing Christmas Cologne maps and preserve existing map folders.
- **Ratings.** Optional online ratings are off by default. Enabling them sends observed nicknames to ThunderSkill. Ratings may be outdated. StatShark lookup is manual.

感谢 / Credits · 55 张历史热力图由 [WT-Heatmaps](https://github.com/maxsupermanhd/wt-heatmaps) 提供。Heatmap images © 2026 Flexcoral, provided by Maxim Zhuchkov (@maxsupermanhd) under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/).
