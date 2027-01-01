"""主窗口：地图与工作区布局，启动及停止后台轮询。"""
from __future__ import annotations

from collections import deque
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from math import isfinite
from pathlib import Path
from threading import Event
from typing import Any

from PySide6.QtCore import QItemSelectionModel, QRect, QSize, Qt, QTimer, QSignalBlocker
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QWidget, QSplitter, QHBoxLayout, QVBoxLayout, QLabel,
    QComboBox, QPushButton, QMessageBox, QListView, QListWidget, QListWidgetItem,
    QCheckBox, QMenu, QAbstractItemView, QLineEdit, QInputDialog, QStackedWidget, QScrollArea, QSizePolicy,
    QDialog, QDialogButtonBox, QApplication, QGridLayout, QTabBar,
)

from ..config import Config, save_game_nickname
from ..i18n import language, map_name, normalize_language, set_language, tr
from ..agent.poller import MAP_REQUEST_GAP_SEC, Poller
from ..agent.chat_translation import ChatTranslator
from ..agent.player_rating import PlayerRatingService
from ..agent import mapimg
from ..agent import mapstatics
from ..agent import air_missions, task_layout
from ..agent.heatmaps import HeatmapArchive, HeatmapPackStatus, heatmap_placement
from ..agent.spawn_detection import MODES as SPAWN_MODES, layout_areas
from ..agent.mapinfo import MapInfo
from ..agent.live_maps import LIVE_FRAME_SEC, LiveMaps, MAP_MODES, map_geometry
from ..agent.roster import CombatEvent, Roster, normalize_key, parse_line, player_key
from ..agent.tier_history import Session, TierHistory
from ..agent.battle import BattleWatcher, FINISHED_MISSION_STATUSES, SELF_QUIT
from ..agent.zone_respawn import DEFAULT_RESPAWN_SECONDS, respawn_seconds_for_source
from ..agent.tickets import TicketEstimate, estimate_population
from ..agent.killcorr import KillCorrelator
from ..agent.threatwatch import NearbyDeathNotice, NearbyDeathWatch, RampageNotice, RampageWatch
from ..agent.events import build_feed
from ..agent.alerts import AlertEngine
from ..agent.telemetry import AttitudeEstimator, parse_state
from ..agent.uiprefs import HEATMAP_CONTROLS, HEATMAP_SWITCHES, LABELS as PANEL_LABELS, UiPrefs, WINDOW_LAYOUTS
from ..store.areas import AREA_TYPES
from ..store.models import MARKER_TYPES, Scheme
from ..store import markers as markers_store
from ..store import scheme_selection
from ..updater import REPOSITORY
from .browser_links import open_https_link
from .collapsible import CollapsibleBox
from .heatmap_layer import HeatmapLayer
from .area_items import AreaItem
from .map_view import MapView, MarkerItem
from .submenu_aim import AimMenu
from .roster_panel import RosterPanel
from .scrolling_text import ScrollingLabel
from .sidebar_actions import ACTION_GAP, ACTION_INSET, ActionCombo, SidebarNavigation, add_action
from .sidebar_wheel import SidebarWheelFilter
from .event_panel import EventPanel
from .alert_panel import AlertPanel
from .combat_overlay import CombatOverlay
from .sfx import Sfx
from .window_chrome import FramelessWindow
from .nav_icons import NavButton, RefreshButton
from .task_filter import mission_name, task_choice_name, task_mode_combo


log = logging.getLogger(__name__)

# 没有实时地图对象(游戏在部署/阵亡界面时 `/map_obj.json` 返回 0 字节)时,
# 上一帧最多再"淡显"保留这么多秒, 超过就只留缓存的占领区/出生点 —— 过期敌人图标不能当情报用。
STALE_HOLD_SEC = 60.0
MAP_HINT_SEC = 15.0
MAP_HINT_NO_VEHICLE_SEC = 60.0
BILIBILI_PROFILE_URL = "https://space.bilibili.com/513525002"
QQ_GROUP = "572188239"
# 手动"刷新重连"时等旧轮询线程退出的上限(秒): 请求自带超时, 通常 <1 秒就停了。
_RECONNECT_WAIT = 5.0
# 刷新时转子至少转这么久: 线程本身 100ms 内就退完, 一闪而过等于没有反馈。
_RECONNECT_MIN_BUSY = 0.5
_MAX_VISIBLE_SCHEME_ROWS = 5
_UNSET = object()


class _StrongSideRoster:
    """只读名单视图: 忽略系别辅助猜测, 供票数人口等不可撤销估计使用。"""

    def __init__(self, roster: Roster):
        self._roster = roster

    def display_names(self) -> list[str]:
        return self._roster.display_names()

    def status_of(self, name: str) -> str:
        return self._roster.status_of(name)

    def side_of(self, name: str) -> str:
        return self._roster.side_of_original(name)


class ElidedLabel(QLabel):
    """单行名称省略显示，悬停可查看全文。"""
    def __init__(self, text=""):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_title(text)

    def set_title(self, text):
        self._full_text = text
        self.setToolTip(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_title(self._full_text)


class NicknameLabel(ScrollingLabel):
    def __init__(self):
        super().__init__(fixed_prefix=tr('我：{0}', ''))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_title(self, text):
        self.setText(text)
        self.setToolTip(text)


class SchemeList(QListWidget):
    def updateGeometries(self):
        super().updateGeometries()
        # Qt updates row geometry when the scrollbar appears, but can leave index widgets at the old width.
        self.updateEditorGeometries()


class WorkspaceSplitter(QSplitter):
    """横屏按工作区实际高度给地图留一个正方形，剩余宽度给侧栏。"""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_landscape()

    def fit_landscape(self) -> None:
        if self.orientation() != Qt.Orientation.Horizontal or self.count() != 2:
            return
        # sizes 已扣除分隔条，也不包含标题栏、状态栏和外边距。
        sizes = self.sizes()
        available = sum(sizes)
        side = min(self.contentsRect().height(), available - self.widget(1).minimumWidth())
        if side > 0 and sizes[0] != side:
            self.setSizes([side, available - side])


class MainWindow(FramelessWindow):
    def __init__(self, cfg: Config, root: Path, parent=None, *, update_resources=None, update_version=None,
                 diagnostic_version=None):
        data_root = root / cfg.data_dir
        ui_prefs = UiPrefs.load(data_root)
        set_language(ui_prefs.language)
        super().__init__(parent)
        self.cfg = cfg
        self.root = root
        self.diagnostic_version = diagnostic_version
        self.update_button = None
        if update_resources and update_version:
            from .update_controls import UpdateButton
            self.update_button = UpdateButton(self, update_resources, update_version)
        self.data_root = data_root
        self.data_root.mkdir(parents=True, exist_ok=True)
        self._library_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="map-library")
        self._library_cancel = Event()
        self._library_future = None
        self._library_clean = None
        self._library_notify = False
        self._library_timer = QTimer(self)
        self._library_timer.setInterval(100)
        self._library_timer.timeout.connect(self._finish_library_scan)

        # 载具识别只在本局有效，阵营根据击杀文案等证据推断。
        self.roster_dir = self.data_root / "roster"     # 只给面板"导出"按钮当输出目录
        self._tiers = TierHistory(self.data_root)
        self._tier_dialog = None
        self._tier_timer = QTimer(self, singleShot=True, interval=20000)
        self._tier_timer.timeout.connect(self._save_tiers)
        self.roster = Roster(my_nick=cfg.identity.my_nick,
                             nation_assist=ui_prefs.nation_assist)
        self.roster.arcade = ui_prefs.tier_arcade
        self._roster_dirty = False

        # 事件路由: 跨批次按 id 去重; 告警引擎用系统提示音(不引额外依赖)
        self._feed_seen: set[int] = set()
        self.alerts = AlertEngine(cfg.alerts)

        self._scene: str | None = None
        self._schemes: list[Scheme] = []
        self._task = None
        self._game_task = None
        self._task_candidate = None
        self._awaiting_battle_map = False
        self._task_catalog_scene = None
        self._task_catalog = []
        self._undo_history = deque(maxlen=50)
        self._shown_schemes = set()
        self._known_scheme_ids: set[str] = set()
        self._scheme_selections = scheme_selection.load(self.data_root)
        self._current: Scheme | None = None
        self._map_info: MapInfo | None = None

        # 界面偏好(右列面板显隐/折叠)。只存 6 个布尔值 —— 与"载具识别不落盘"是两码事。
        self.ui_prefs = ui_prefs
        self.resource_root = update_resources or root
        self._heatmaps = HeatmapArchive(self.data_root, self.resource_root)
        self._heatmap_target = (None, None, None, False)
        self._heatmap_selection = None
        self._failed_custom_heatmap = None
        self._last_heatmap_diagnostic = None
        self.heatmap_status = ""
        self._chat_status = tr("已开启，等待外语消息")
        self._chat_translator = ChatTranslator(self)
        self._chat_translator.translated.connect(self._on_chat_translated)
        self._chat_translator.status_changed.connect(self._on_translation_status)
        # 联网评分（默认关）：结果只在本局内存，换局即清。
        rating_agent = f"WTMonitorTerminal/{diagnostic_version}" if diagnostic_version else "WTMonitorTerminal"
        self._ratings = PlayerRatingService(self, user_agent=rating_agent)
        self._ratings.rated.connect(self._on_player_rated)
        self._ratings.status_changed.connect(self._on_rating_status)
        self._rating_notice = ""
        self.panels: dict[str, CollapsibleBox] = {}
        self._portrait = False
        self._portrait_map_fraction = 0.64
        # 对局边界(载具识别池"每一局清一次"的触发器, 见 src/agent/battle.py)
        self.battle = BattleWatcher()
        self._clock = time.monotonic            # 本地时钟(测试可替换)
        self._map_hint_after = float("-inf")
        self._last_no_vehicle_at = float("-inf")
        self._had_live_objects = False
        self.map_data_hint = ""
        self._tickets = TicketEstimate(freshness=LIVE_FRAME_SEC)
        self._ticket_battle_active = False
        self._ticket_mission_finished = False
        self._ticket_scene = None
        # 击杀文案 ↔ 地图图标消失关联(敌我判定补强): 帧史/锚点/延迟判定, 全部本局内存
        self._killcorr = KillCorrelator()
        self._killcorr_timer = QTimer(self, singleShot=True, interval=500)
        self._killcorr_timer.timeout.connect(self._flush_kill_judgments)
        self._corr_seen: set[tuple[str, str, float]] = set()     # 同一次击杀的重复文案只报一次
        # 威胁告警检测附近队友连续阵亡和同一玩家连续击杀。
        # 半径: 面板里调过(ui_state.json)优先, 否则用 config.yaml; 时钟由调用处显式传 now
        ac = cfg.alerts
        self._nearby = NearbyDeathWatch(radius=ac.nearby_radius,
                                        count=ac.nearby_count, window=ac.nearby_window)
        self._rampage = RampageWatch(gap=ac.rampage_gap, count=ac.rampage_count)
        # 自定义音效(只服务威胁告警; 空路径=静音; 发声 API 全项目只许在 sfx.py)
        self._sfx = Sfx(ac.sound_file, parent=self)
        # 独立置顶透明小窗: 交战车型速览 + 告警横幅(浮在游戏画面右侧, 点击穿透)
        oc = cfg.combat_overlay
        self._combat_overlay = CombatOverlay(ttl=oc.ttl, max_rows=oc.max_rows) if oc.enabled else None
        self._combat_position_dialog = None
        if self._combat_overlay is not None:
            self._combat_overlay.set_position_preference(ui_prefs.combat_overlay_position)
            self._combat_overlay.set_scale(ui_prefs.combat_overlay_scale)
        self.clear_log: list[str] = []          # 每次清空的原因留痕(悬案终结器)
        self._veh_kind = "unknown"            # 我在开的载体类型: air/ground/other/unknown
        self._aircraft_at = float("-inf")      # 最近一次地图帧确认 Player 是飞机
        self._online = False                  # 8111 接口是否在线(刷新按钮据此点亮)
        self._map_locked = False              # 手动选图(离线规划)后锁住, 不再跟随游戏地图
        self._library_mode = False
        self._game_scene = None
        self._game_image = None
        self._game_image_info = None
        from ..agent.radio_alerts import RadioAlerts
        self._radio_alerts = RadioAlerts()
        self._live_maps = LiveMaps()
        self._desktop_live_map = None
        self._display_image_scene = None      # 禁止拿上一张图的底图执行新任务缩放
        self._game_objects = []
        self._game_objects_map = None
        self._game_objects_scene = None
        self._game_objects_at = -1e9
        self._cache_display_scene = None
        self._statics_fp: dict[str, str] = {}   # 场景 -> 静态要素指纹(避免每帧写盘)
        self._last_live_at: float = -1e9        # 上一次真正拿到地图对象的时刻(过期保留用)

        self.setWindowTitle(tr("War Thunder 战术终端"))
        screen = self.screen().availableGeometry()
        if ui_prefs.window_layout == "portrait" or (
                ui_prefs.window_layout == "auto" and screen.height() > screen.width()):
            self.resize(min(900, screen.width(), round(screen.height() * 0.60)),
                        min(1600, screen.height()))
        else:
            self.resize(1280, 800)

        from .fire_hotkeys import FireHotkeys
        self.fire_hotkeys = FireHotkeys(self)
        self._build_ui()
        self.map_view.setFocus()
        self._wire()
        self._apply_ui_prefs()
        self._restore_window_geometry()
        self._sync_window_layout()

        self._retiring_poller: Poller | None = None    # 刷新时正在退出的旧轮询线程
        self._reconnect_deadline = 0.0
        self._reconnect_busy_until = 0.0
        self._reconnect_overdue = False                 # 旧线程超时未退, 已经宽限过一轮
        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(60)
        self._reconnect_timer.timeout.connect(self._poll_reconnect)
        if self.ui_prefs.chat_translation:
            self._chat_translator.start()
        if self.ui_prefs.online_rating:
            self._ratings.start()
        self._create_poller()
        # 先给实时地图和单位让出磁盘与 CPU，离线启动也会自动整理。
        self._startup_library_timer = QTimer(self)
        self._startup_library_timer.setSingleShot(True)
        self._startup_library_timer.timeout.connect(self.maintain_map_library)
        self._startup_library_timer.start(3000)

        self.roster_panel.set_roster(self.roster, cfg.identity.my_nick)
        self.roster_panel.export_requested.connect(self._export_roster)
        self.roster_panel.clear_requested.connect(self._clear_roster)
        self.roster_panel.alive_only_changed.connect(self._on_alive_only)
        self.roster_panel.highlight_killers_changed.connect(self._on_highlight_killers)
        self.roster_panel.nation_assist_changed.connect(self._on_nation_assist)
        self.roster_panel.online_rating_changed.connect(self._on_online_rating)
        self._roster_width_timer = QTimer(self, singleShot=True, interval=300)
        self._roster_width_timer.timeout.connect(self._save_ui_prefs)
        self.roster_panel.name_width_changed.connect(self._on_roster_name_width)
        # 威胁告警面板 ↔ 检测器/地图/音效 的接线(半径改动即生效并持久化)
        self._wire_threat_alerts()
        # 悬浮窗: show 在主窗口之后, 位置贴屏幕右缘(或 config 指定)
        if self._combat_overlay is not None:
            self._combat_overlay.show()
            self._combat_overlay.place_default(cfg.combat_overlay.x, cfg.combat_overlay.y)
        # 面板 1s 刷一次就够: 战斗文案每秒都在来, 每次事件都重建树会吃掉 UI 线程
        self._roster_timer = QTimer(self)
        self._roster_timer.setInterval(1000)
        self._roster_timer.timeout.connect(self._tick_roster)
        self._roster_timer.timeout.connect(self._expire_game_objects)
        self._roster_timer.timeout.connect(self._refresh_context)
        self._roster_timer.start()

        from ..web.desktop import PhoneMirror
        self.phone_mirror = PhoneMirror(self)
        self.fire_hotkeys.apply()
        self.phone_mirror.changed.connect(self._refresh_context)
        if cfg.web.enabled:
            self.phone_mirror.start()

        QTimer.singleShot(0, self._maybe_show_unconnected)
        self._refresh_context()

    def edit_game_nickname(self) -> None:
        nickname, accepted = QInputDialog.getText(
            self, tr("游戏昵称"), tr("填写自己的游戏昵称（与游戏内一致）："), text=self.cfg.identity.my_nick)
        if not accepted:
            return
        nickname = nickname.strip()
        if not nickname:
            QMessageBox.warning(self, tr("游戏昵称"), tr("请填写自己的游戏昵称。"))
            return
        if nickname == self.cfg.identity.my_nick:
            return
        try:
            save_game_nickname(self.root / "config.yaml", nickname)
        except Exception as error:
            QMessageBox.warning(self, tr("保存失败"), tr('昵称未保存：{0}', error))
            return
        self.cfg.identity.my_nick = nickname
        self.roster.set_my_nick(nickname)
        if self._tier_dialog is not None:
            self._tier_dialog.close()
            self._tier_dialog.deleteLater()
            self._tier_dialog = None
        self._tiers.session.row = None
        self.roster_panel.set_roster(self.roster, nickname)
        self._roster_dirty = False
        self.nickname_button.setText(tr("修改昵称"))
        self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()))
        self._update_badges()
        self.statusBar().showMessage(tr("游戏昵称已保存并生效"), 5000)

    def _show_project_support(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("支持项目"))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr("愿意支持这个项目，或分享使用建议吗？")))
        link_buttons = []

        def launch_finished(opened: bool) -> None:
            if opened:
                dialog.accept()
            else:
                for button in link_buttons:
                    button.setEnabled(True)
                QMessageBox.warning(dialog, dialog.windowTitle(), tr("无法打开系统默认浏览器。"))

        def open_link(url: str) -> None:
            for button in link_buttons:
                button.setEnabled(False)
            open_https_link(url, dialog, launch_finished)

        for label, url in (
            ("GitHub · 点 Star 或提 Issue", f"https://github.com/{REPOSITORY}"),
            ("B 站 · 关注或私信 UP 主", BILIBILI_PROFILE_URL),
        ):
            button = QPushButton(tr(label), dialog)
            button.setAutoDefault(False)
            link_buttons.append(button)
            button.clicked.connect(lambda checked=False, target=url: open_link(target))
            layout.addWidget(button)

        group_label = tr("QQ 群 {0} · 复制群号", QQ_GROUP)
        group_button = QPushButton(group_label, dialog)
        group_button.setAutoDefault(False)
        reset_label = QTimer(group_button)
        reset_label.setSingleShot(True)
        reset_label.timeout.connect(lambda: group_button.setText(group_label))

        def copy_group_number() -> None:
            QApplication.clipboard().setText(QQ_GROUP)
            group_button.setText(tr("QQ 群 {0} · 已复制", QQ_GROUP))
            reset_label.start(1800)

        group_button.clicked.connect(copy_group_number)
        layout.addWidget(group_button)

        buttons = QDialogButtonBox(dialog)
        close = buttons.addButton(tr("关闭"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        close.setFocus()
        dialog.exec()

    # ---------------- UI build ----------------
    def _build_ui(self):
        central = QWidget()
        outer = self.workspace_layout = QVBoxLayout(central)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)

        split = WorkspaceSplitter(Qt.Horizontal)
        self.split = split

        self.map_view = MapView(self)
        # 无地平仪机型(F-15EX 等)：用 /state 反推姿态；真数据一到就原样放行
        self._att_raw = None
        self._st_sample = None
        self._att_est = AttitudeEstimator()
        self._att_rx = 0.0          # 最近一次 /indicators 到达（本地时钟）
        self._st_rx = 0.0           # 最近一次 /state 到达
        self._att_vehicle = ""      # 换机型时清掉估算历史
        self._heatmap_layer = HeatmapLayer(self.map_view)
        self._heatmap_layer.failed.connect(self._heatmap_load_status)
        split.addWidget(self.map_view)

        right = QWidget()
        right_layout = self.sidebar_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)
        right.setMinimumWidth(326)
        split.setChildrenCollapsible(False)
        self.context_row = QWidget()
        context_row_layout = QHBoxLayout(self.context_row)
        context_row_layout.setContentsMargins(0, 0, 0, 0)
        context = self.workspace_context = QWidget()
        context_row_layout.addWidget(context)
        context.setObjectName("sidebarContext")
        context_layout = QVBoxLayout(context)
        context_layout.setContentsMargins(10, 8, 10, 8)
        context_layout.setSpacing(4)
        heading = QHBoxLayout()
        self.map_title = ElidedLabel(tr("等待地图"))
        self.map_title.setObjectName("mapTitle")
        self.context_badge = QLabel(tr("等待游戏"))
        self.context_badge.setObjectName("contextBadge")
        heading.addWidget(self.map_title, 1)
        heading.addWidget(self.context_badge)
        # 断开连接时点它立刻重连(重开轮询线程并重新探测 8111 端口)
        self.reconnect_button = RefreshButton(tr("刷新重连"))
        self.reconnect_button.clicked.connect(self.reconnect_now)
        heading.addWidget(self.reconnect_button)
        context_layout.addLayout(heading)
        identity_row = QGridLayout()
        identity_row.setVerticalSpacing(3)
        identity_row.setColumnStretch(0, 1)
        self.nickname_label = NicknameLabel()
        self.nickname_label.setObjectName("nicknameLabel")
        self.nickname_label.set_title(tr('我：{0}', self.cfg.identity.my_nick) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
        identity_row.addWidget(self.nickname_label, 0, 0)
        self.support_button = NavButton("like", tr("点赞与反馈"))
        self.support_button.setCheckable(False)
        self.support_button.setFixedSize(28, 28)
        self.support_button.clicked.connect(self._show_project_support)
        identity_row.addWidget(self.support_button, 0, 1, Qt.AlignmentFlag.AlignVCenter)
        self.nickname_button = QPushButton(tr("修改昵称") if self.cfg.identity.my_nick else tr("设置昵称"))
        self.nickname_button.setToolTip(tr("设置自己的游戏昵称，用于本局敌友识别"))
        self.nickname_button.clicked.connect(self.edit_game_nickname)
        identity_row.addWidget(self.nickname_button, 0, 2, Qt.AlignmentFlag.AlignVCenter)
        from .update_controls import show_diagnostics
        if self.update_button is not None:
            identity_row.addWidget(self.update_button, 0, 3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.diagnostics_button = QPushButton(tr("诊断"))
        self.diagnostics_button.setToolTip(tr("查看并复制诊断报告"))
        self.diagnostics_button.clicked.connect(lambda: show_diagnostics(self))
        diagnostics_row = int(self.update_button is not None)
        identity_row.addWidget(self.diagnostics_button, diagnostics_row, 3, Qt.AlignmentFlag.AlignRight)
        history_row = QHBoxLayout()
        history_row.setSpacing(8)
        self.history_button = QPushButton(tr("分房统计"))
        self.history_button.setToolTip(tr("查看个人班长率、壮丁率和四档分布"))
        self.history_button.setStyleSheet("QPushButton {padding:1px 8px}")
        self.history_button.clicked.connect(self._show_tiers)
        history_row.addWidget(self.history_button)
        self.context_hint = QLabel(tr("等待地图"))
        self.context_hint.setObjectName("contextHint")
        self.context_hint.setWordWrap(True)
        history_row.addWidget(self.context_hint, 1)
        identity_row.addLayout(history_row, 1, 0, 1, 4 - diagnostics_row)
        context_layout.addLayout(identity_row)
        right_layout.addWidget(self.context_row)
        self.sidebar_buttons = {}
        for key, title in (("panels", tr("面板设置")), ("map", tr("地图显示")),
                           ("vehicle", tr("载具状态显示")), ("library", tr("地图库")), ("phone", tr("手机显示"))):
            button = NavButton(key, title)
            button.clicked.connect(lambda _checked=False, k=key: self._toggle_sidebar(k))
            self.sidebar_buttons[key] = button
        self.sidebar_back = NavButton("back", tr("当前战况"))
        self.sidebar_back.setCheckable(False)
        self.sidebar_back.clicked.connect(self._back_to_workspace)
        self.navigation = SidebarNavigation((*self.sidebar_buttons.values(), self.sidebar_back), self.context_row)
        right_layout.addLayout(self.navigation)
        self.workspace_tabs = QTabBar()
        self.workspace_tabs.setObjectName("workspaceTabs")
        self.workspace_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.workspace_tabs.setUsesScrollButtons(False)
        self.workspace_tabs.setDrawBase(False)
        self._workspace_tab_indices = {}
        for key, title in (("roster", "载具识别"), ("events", "战场事件"),
                           ("schemes", "标点方案"), ("alerts", "威胁告警")):
            i = self.workspace_tabs.addTab(tr(title))
            self._workspace_tab_indices[key] = i
            self.workspace_tabs.setTabData(i, key)
            self.workspace_tabs.setTabToolTip(i, tr(PANEL_LABELS[key]))
            if key != "alerts":
                badge = QLabel()
                badge.setProperty("workspaceCount", True)
                badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self.workspace_tabs.setTabButton(i, QTabBar.ButtonPosition.RightSide, badge)
        self.workspace_tabs.hide()
        right_layout.addWidget(self.workspace_tabs)
        self.sidebar_stack = QStackedWidget()
        self.sidebar_stack.currentChanged.connect(
            lambda index: self.navigation.follow_page(self.sidebar_stack.widget(index)))
        self.sidebar_wheel_filter = SidebarWheelFilter(self.sidebar_stack)
        right_layout.addWidget(self.sidebar_stack, 1)
        self.live_sidebar = QWidget()
        self.live_scroll = QScrollArea()
        self.live_scroll.setWidgetResizable(True)
        self.live_scroll.setWidget(self.live_sidebar)
        self.sidebar_stack.addWidget(self.live_scroll)
        self.sidebar_pages = {}
        self.sidebar_scrolls = {}
        self._sidebar_page = "live"
        # 顶对齐堆叠(K-2): 每个面板按最小高度排布 + 底部一个弹性占位 =>
        # 折叠某个面板后, 下面的面板自动往上挪, 不再留一坨被拉伸出来的空白。
        rv = self.right_vbox = QVBoxLayout(self.live_sidebar); rv.setContentsMargins(0, 0, 0, 0)

        # 战场事件流由名单提供阵营信息，默认折叠。
        self.event_panel = EventPanel()
        ev_box = CollapsibleBox(tr(PANEL_LABELS["events"]))
        ev_box.set_body(self.event_panel)
        self.event_panel.setMinimumHeight(110)   # 最小高度给内容而不是箱子: 折叠时才不留空
        rv.addWidget(ev_box)
        self.panels["events"] = ev_box

        self.alert_panel = AlertPanel(sound_file=self.cfg.alerts.sound_file)
        al_box = CollapsibleBox(tr(PANEL_LABELS["alerts"]))
        al_box.set_body(self.alert_panel)
        rv.addWidget(al_box)
        self.panels["alerts"] = al_box

        # 方案面板
        gb = QWidget()
        gbl = QVBoxLayout(gb)
        sc_box = CollapsibleBox(tr(PANEL_LABELS["schemes"]))
        # 标题和正文从外层统一内缩，避免三列按钮再缩进一次。
        sc_box.layout().setContentsMargins(ACTION_INSET, 0, ACTION_INSET, 0)
        sc_box.body.layout().setContentsMargins(0, 2, 0, 2)
        gbl.setContentsMargins(0, 6, 0, 6)
        b_new = QPushButton(tr("新建")); b_new.clicked.connect(self._new_scheme)
        b_ren = QPushButton(tr("重命名")); b_ren.clicked.connect(self._rename_current)
        b_del = QPushButton(tr("删除")); b_del.clicked.connect(self._delete_current)
        b_bind = QPushButton(tr("绑定任务…")); b_bind.clicked.connect(self._bind_current_task)
        b_new.setProperty("primary", True)
        b_del.setProperty("destructive", True)
        self.scheme_actions = {"new": b_new, "rename": b_ren, "delete": b_del, "bind": b_bind}
        self.export_scheme_button = ActionCombo(tr("导出方案"))
        self.export_scheme_button.setToolTip(tr("复制分享码，或按 Ctrl+Shift+E 导出带标签和备注的 Markdown / JSON。"))
        export_menu = self.export_scheme_button.menu()
        compact = export_menu.addAction(tr("复制汉字短码"), lambda: self._export_scheme(chinese=True))
        compact.setIconText(tr("复制汉字码"))
        standard = export_menu.addAction(tr("复制字母数字码"), self._export_scheme)
        standard.setIconText(tr("复制英数码"))
        self._copy_actions = export_menu.actions()
        files = export_menu.addAction(tr("导出 Markdown / JSON…"), self._export_files)
        files.setIconText(tr("导出文件…"))
        self._export_shortcut = QShortcut(QKeySequence("Ctrl+Shift+E"), self)
        self._export_shortcut.activated.connect(self._export_files)
        import_button = QPushButton(tr("导入方案…"))
        import_button.clicked.connect(self._import_scheme)
        import_button.setToolTip(tr('导入分享码，或按 Ctrl+Shift+I 批量导入 MD、JSON、TXT。也可拖放到主窗口。'))
        self.setAcceptDrops(True)
        self._batch_shortcut = QShortcut(QKeySequence("Ctrl+Shift+I"), self)
        self._batch_shortcut.activated.connect(self._import_batch)
        for buttons in ((b_new, b_ren, b_del), (b_bind, self.export_scheme_button, import_button)):
            row = QHBoxLayout()
            row.setSpacing(ACTION_GAP)
            for button in buttons:
                button.setProperty("schemeAction", True)
                add_action(row, button)
            gbl.addLayout(row)
        self.scheme_task = QPushButton()
        self.scheme_task.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.scheme_task.clicked.connect(self._choose_live_task)
        gbl.addWidget(self.scheme_task)

        # 点击列表项切换方案。
        self.scheme_list = SchemeList()
        self.scheme_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scheme_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.scheme_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.scheme_list.customContextMenuRequested.connect(self._scheme_menu)
        self.scheme_list.setToolTip(tr("点一下切换方案；优先载入当前任务的方案"))
        self.scheme_list.currentItemChanged.connect(self._on_scheme_clicked)
        gbl.addWidget(self.scheme_list)
        self.scheme_empty = QLabel(tr("暂无方案，点击「新建」开始标点"))
        self.scheme_empty.setProperty("muted", True)
        self.scheme_empty.setWordWrap(True)
        gbl.addWidget(self.scheme_empty)

        self.scheme_visibility_hint = QLabel()
        self.scheme_visibility_hint.setProperty("muted", True)
        self.scheme_visibility_hint.setWordWrap(True)
        self.scheme_visibility_hint.hide()
        gbl.addWidget(self.scheme_visibility_hint)

        self.marker_section = CollapsibleBox(tr("标点与区域"), collapsed=True)
        marker_body = QWidget()
        marker_layout = QVBoxLayout(marker_body)
        marker_layout.setContentsMargins(0, 0, 0, 0)
        self.marker_list = QListWidget()
        self.marker_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.marker_list.setToolTip(tr("单击选中，双击定位"))
        self.marker_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.marker_list.customContextMenuRequested.connect(self._area_list_menu)
        self.marker_list.setMinimumHeight(60)
        self.marker_list.setMaximumHeight(100)
        marker_layout.addWidget(self.marker_list)
        self.marker_empty = QLabel(tr("暂无标点或区域"))
        self.marker_empty.setProperty("muted", True)
        marker_layout.addWidget(self.marker_empty)
        self.marker_section.set_body(marker_body)
        gbl.addWidget(self.marker_section)
        sc_box.set_body(gb)
        rv.addWidget(sc_box)
        self.panels["schemes"] = sc_box

        # 载具识别面板(仅本局)
        self.roster_panel = RosterPanel()
        rs_box = CollapsibleBox(tr(PANEL_LABELS["roster"]))
        rs_box.set_body(self.roster_panel)
        self.roster_panel.setMinimumHeight(220)
        # 名单展开时优先分配剩余高度。
        rv.addWidget(rs_box, 11)
        self.panels["roster"] = rs_box

        rv.addStretch(1)
        split.addWidget(right)
        self.right_widget = right

        split.splitterMoved.connect(self._remember_workspace_split)
        self.workspace_tabs.currentChanged.connect(self._sync_workspace_panels)
        outer.addWidget(split, 1)
        self.setCentralWidget(central)

        self._refresh_scheme_list()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "right_widget"):
            self._sync_window_layout()

    def _restore_window_geometry(self) -> None:
        saved = self.ui_prefs.window_geometry
        if saved is None:
            return
        rect = QRect(*saved)
        screen = (QApplication.screenAt(rect.center()) or QApplication.screenAt(rect.topLeft())
                  or QApplication.primaryScreen())
        area = screen.availableGeometry()
        width = min(rect.width(), area.width())
        height = min(rect.height(), area.height())
        x = min(max(rect.x(), area.left()), area.right() - width + 1)
        y = min(max(rect.y(), area.top()), area.bottom() - height + 1)
        self.setScreen(screen)
        self.setGeometry(x, y, width, height)
        if self.ui_prefs.window_maximized:
            self.setWindowState(Qt.WindowState.WindowMaximized)

    def set_window_layout(self, mode: str) -> None:
        if mode not in WINDOW_LAYOUTS or self.ui_prefs.window_layout == mode:
            return
        self.ui_prefs.window_layout = mode
        self._save_ui_prefs()
        self._sync_window_layout()

    def _remember_workspace_split(self, _position, _index) -> None:
        first, second = self.split.sizes()
        if self._portrait and first + second:
            self._portrait_map_fraction = first / (first + second)

    def _sync_window_layout(self) -> None:
        mode = self.ui_prefs.window_layout
        portrait = mode == "portrait" or (mode == "auto" and self.height() > self.width())
        changed = portrait != self._portrait
        if changed:
            self._portrait = portrait
            if portrait:
                self.workspace_layout.insertWidget(0, self.context_row)
            else:
                self.sidebar_layout.insertWidget(0, self.context_row)
            self.context_row.show()
            self.sidebar_layout.setContentsMargins(*((0, 0, 0, 0) if portrait else (6, 0, 0, 0)))
            self.sidebar_layout.setSpacing(4 if portrait else 8)
            for button in (*self.sidebar_buttons.values(), self.sidebar_back):
                button.setFixedHeight(32 if portrait else 40)
            self.right_widget.setMinimumHeight(145 if portrait else 0)
            self.roster_panel.setMinimumHeight(145 if portrait else 220)
            self.roster_panel.set_portrait(portrait)
            self.map_view.setMaximumHeight(16777215)
            self.split.setOrientation(Qt.Orientation.Vertical if portrait else Qt.Orientation.Horizontal)
            self._sync_workspace_panels()
        if portrait:
            available = self.centralWidget().contentsRect()
            height = (available.height() - self.workspace_context.sizeHint().height()
                      - self.workspace_layout.spacing() - self.split.handleWidth() - 8)
            width = max(100, available.width() - 8)
            self.map_view.setMaximumHeight(width)
            map_height = min(width, round(height * self._portrait_map_fraction), max(120, height - 245))
            self.split.setSizes([map_height, height - map_height])
        elif changed:
            self.split.fit_landscape()

    def _sync_workspace_panels(self, _index=None) -> None:
        tabs = self.workspace_tabs
        tabbed = self._portrait and self._sidebar_page == "live"
        selected = None
        if tabbed:
            with QSignalBlocker(tabs):
                for i in range(tabs.count()):
                    tabs.setTabVisible(i, self.ui_prefs.visible(tabs.tabData(i)))
                index = tabs.currentIndex()
                if index >= 0 and tabs.isTabVisible(index):
                    selected = tabs.tabData(index)
        tabs.setVisible(tabbed and selected is not None)
        for key, box in self.panels.items():
            if box.parentWidget() is self.live_sidebar:
                box.set_tabbed(self._portrait)
                box.setVisible(key == selected if tabbed else self.ui_prefs.visible(key))
                stretch = 1 if self._portrait else (11 if key == "roster" else 0)
                self.right_vbox.setStretchFactor(box, stretch)
            else:
                box.set_tabbed(False)
        self.right_vbox.setStretch(self.right_vbox.count() - 1, int(not self._portrait))

    def _wire(self):
        self.marker_list.itemDoubleClicked.connect(self._on_marker_dbl)
        self.marker_list.itemSelectionChanged.connect(self._on_marker_selected)
        self._undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
        self._undo_shortcut.activated.connect(self._undo_edit)
        for widget in (self.map_view, self.marker_list, self.scheme_list):
            for keys, callback in (("Ctrl+C", self.map_view.copy_annotations),
                                   ("Ctrl+V", self.map_view.paste_annotations),
                                   ("Ctrl+Shift+V", lambda: self.map_view.paste_annotations(in_place=True)),
                                   ("Ctrl+X", self.map_view.move_selected_annotations)):
                shortcut = QShortcut(QKeySequence(keys), widget)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.activated.connect(callback)
        for keys in ("Delete", "Backspace"):
            shortcut = QShortcut(QKeySequence(keys), self.marker_list)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.map_view.delete_selected_annotations)
        self.map_view._scene.selectionChanged.connect(self._on_map_selection_changed)
        self.map_view.interaction_changed.connect(self._refresh_context)
        self._end_edit_shortcut = QShortcut(QKeySequence("Esc"), self)
        self._end_edit_shortcut.activated.connect(self._end_edit_if_active)
        # 监听 map_view 方案变更以刷新 combo
        self.map_view.active_scheme_changed.connect(self._refresh_scheme_list)
        # 按载具类型记忆地图叠加层选择。
        self.map_view.overlay_items_changed.connect(self._on_overlay_items)
        self.map_view.display_settings_changed.connect(self._refresh_sidebar_settings)
        self.map_view.display_settings_changed.connect(self._refresh_context)
        self.map_view.fixed_crop_changed.connect(self._save_fixed_crop)
        self.map_view.follow_player_changed.connect(self._save_follow_player)
        for key, box in self.panels.items():
            box.toggled.connect(lambda collapsed, k=key: self._on_box_toggled(k, collapsed))

    # ---------------- 威胁告警(附近队友连死 / 同一人连续击杀) ----------------
    def _wire_threat_alerts(self) -> None:
        """地图中的警戒半径用于告警判定。侧栏告警面板负责音效。"""
        # 换图 / 换可视区后 map_view 会按新边长重算半径 → 判定跟着走(看到的圈 = 判定的圈)
        self.map_view.guard_radius_changed.connect(self._nearby.set_radius)
        ratio = self.ui_prefs.guard_radius
        self._on_guard_radius(self.cfg.alerts.nearby_radius if ratio is None else ratio, persist=False)
        self.alert_panel.sound_file_changed.connect(self._sfx.set_path)
        self.alert_panel.test_sound_requested.connect(self._sfx.play)

    def _on_guard_radius(self, ratio: float, persist: bool = True) -> None:
        """面板上的比例 → 圈 = **可视区边长 × 比例**; 判定半径由 map_view 回传(同一个圈)。"""
        self.map_view.set_guard_ratio(ratio)
        if persist:
            self.ui_prefs.set_guard_radius(self.map_view._guard_ratio)
            self._save_ui_prefs()

    def _on_guard_circle(self, on: bool) -> None:
        self.map_view.settings.guard_circle = self.ui_prefs.guard_circle = bool(on)
        self._save_ui_prefs()
        self.map_view.refresh_display()
        self._refresh_sidebar_settings()

    def set_teammate_heading(self, on: bool) -> None:
        self.map_view.settings.teammate_heading = self.ui_prefs.teammate_heading = bool(on)
        self._save_ui_prefs()
        self.map_view.refresh_display()

    def set_map_display_option(self, key: str, on: bool) -> None:
        setattr(self.map_view.settings, key, on)
        if key in ("teammate_trails", "teammate_deaths", "zone_candidates"):
            setattr(self.ui_prefs, key, on)
            self._save_ui_prefs()
        self.map_view.refresh_display()
        self.map_view.display_settings_changed.emit()

    def set_heatmap_option(self, key, value):
        if key in HEATMAP_SWITCHES:
            value = bool(value)
        elif key in HEATMAP_CONTROLS:
            value = max(0, min(HEATMAP_CONTROLS[key][1], int(value)))
        else:
            return
        if value != getattr(self.ui_prefs, key):
            setattr(self.ui_prefs, key, value)
            self._save_ui_prefs()
            if key == "map_base_opacity":
                self.map_view.set_base_opacity(value)
                self._refresh_heatmap_panels()
            else:
                self._refresh_heatmap()

    def _set_heatmap_target(self, scene=None, info=None, *, offline=False, public_level=None):
        meta = mapimg.read_meta(self.data_root, scene) if scene else {}
        self._heatmap_target = (public_level or meta.get("public_level"), info,
                                meta.get("public_image"), offline)
        self._refresh_heatmap()

    def _refresh_heatmap(self):
        prefs = self.ui_prefs
        enabled = prefs.heatmap_library if self._library_mode else prefs.heatmap_live
        opacity = prefs.heatmap_opacity
        replay = getattr(self.map_view, "replay_workspace", None)
        if replay is not None:
            enabled = prefs.replay_layer == "heatmap"
            opacity = replay.opacity.value()
        level, info, texture, offline = self._heatmap_target
        selection = self._heatmaps.select(level, failed_custom=self._failed_custom_heatmap) if enabled else None
        self._heatmap_selection = selection
        asset = selection.asset if selection else None
        placement = heatmap_placement(asset, info, texture, offline=offline)
        if replay is not None and not enabled:
            self._heatmap_layer.suspend()
        else:
            self._heatmap_layer.show_map(asset, placement, opacity, prefs.heatmap_contrast,
                                         prefs.heatmap_red, prefs.heatmap_blue)
        if selection:
            if selection.status is HeatmapPackStatus.MISSING:
                self.heatmap_status = tr("热力图资源包缺失")
                self._record_heatmap("HEATMAP_PACK_MISSING")
            elif selection.status is HeatmapPackStatus.UNREADABLE:
                self.heatmap_status = tr("热力图资源包损坏或无法读取")
                self._record_heatmap("HEATMAP_IMAGE_READ_FAILED" if selection.reason == "custom-image-unreadable"
                                     else "HEATMAP_PACK_UNREADABLE")
            elif placement is None:
                self.heatmap_status = tr("当前地图暂无热力图")
                self._record_heatmap("HEATMAP_NO_MAP")
            elif self._heatmap_layer.read_failed:
                self.heatmap_status = tr("热力图资源包损坏或无法读取")
                self._record_heatmap("HEATMAP_IMAGE_READ_FAILED")
            else:
                self._record_heatmap("HEATMAP_READY")
        else:
            self.heatmap_status = ""
        self._refresh_heatmap_panels()

    def _heatmap_load_status(self, failed):
        selection = self._heatmap_selection
        if failed and selection is not None and selection.source == "custom" and selection.asset is not None:
            self._failed_custom_heatmap = selection.asset
            self._refresh_heatmap()
            return
        self.heatmap_status = tr("热力图资源包损坏或无法读取") if failed else ""
        if failed:
            self._record_heatmap("HEATMAP_IMAGE_READ_FAILED")
        self._refresh_heatmap_panels()

    def _record_heatmap(self, code):
        if not self.diagnostic_version or self._heatmap_selection is None:
            return
        selection = self._heatmap_selection
        event = code, selection.source, selection.reason
        if event != self._last_heatmap_diagnostic:
            self._last_heatmap_diagnostic = event
            log.log(logging.INFO if code in ("HEATMAP_READY", "HEATMAP_NO_MAP") else logging.WARNING,
                    "热力图：%s（来源 %s%s）", code, selection.source,
                    f"，原因 {selection.reason}" if selection.reason else "")

    def _refresh_heatmap_panels(self):
        replay = getattr(self.map_view, "replay_workspace", None)
        if replay is not None:
            replay.sync_layers(self.heatmap_status, self._heatmap_layer.visible)
        for key in ("map", "library"):
            page = self.sidebar_pages.get(key)
            owner = getattr(page, "editor", page)
            panel = getattr(owner, "heatmap_panel", None)
            if panel is not None:
                panel.refresh()

    def _save_fixed_crop(self, enabled: bool) -> None:
        if self.ui_prefs.fixed_crop != enabled:
            self.ui_prefs.fixed_crop = enabled
            self._save_ui_prefs()

    def _save_follow_player(self, enabled: bool) -> None:
        if self.ui_prefs.follow_player != bool(enabled):
            self.ui_prefs.follow_player = bool(enabled)
            self._save_ui_prefs()

    def set_follow_zoom(self, multiplier: float) -> None:
        self.map_view.set_follow_zoom(multiplier)
        self.ui_prefs.follow_zoom = self.map_view.follow_zoom
        self._save_ui_prefs()

    def set_rampage_alerts(self, enabled: bool) -> None:
        self.ui_prefs.rampage_alerts = bool(enabled)
        if not enabled:
            self._rampage.clear_streaks()
        self._save_ui_prefs()

    def set_nearby_death_popup(self, enabled: bool) -> None:
        self.ui_prefs.nearby_death_popup = bool(enabled)
        if not enabled and self._combat_overlay is not None:
            self._combat_overlay.hide_nearby_alert()
        self._save_ui_prefs()

    def set_combat_overlay_rows(self, enabled: bool) -> None:
        self.ui_prefs.combat_overlay_rows = bool(enabled)
        if not enabled and self._combat_overlay is not None:
            self._combat_overlay.clear_rows()
        self._save_ui_prefs()

    def set_combat_overlay_position(self, position) -> bool:
        """只调整位置，保留当前缩放。"""
        return self.set_combat_overlay_position_and_scale(position, self.ui_prefs.combat_overlay_scale)

    def set_combat_overlay_position_and_scale(self, position, scale) -> bool:
        """一次保存弹窗位置与大小；失败时两项一起回滚且不改变实时弹窗。"""
        previous_position = self.ui_prefs.combat_overlay_position
        previous_scale = self.ui_prefs.combat_overlay_scale
        self.ui_prefs.set_combat_overlay_position(position)
        self.ui_prefs.set_combat_overlay_scale(scale)
        if self.ui_prefs.save(self.data_root) is None:
            self.ui_prefs.set_combat_overlay_position(previous_position)
            self.ui_prefs.set_combat_overlay_scale(previous_scale)
            return False
        if self._combat_overlay is not None:
            self._combat_overlay.set_position_preference(self.ui_prefs.combat_overlay_position)
            self._combat_overlay.set_scale(self.ui_prefs.combat_overlay_scale)
        return True

    def open_combat_overlay_position_dialog(self):
        if self._combat_overlay is None:
            return None
        dialog = getattr(self, "_combat_position_dialog", None)
        if dialog is not None:
            dialog.raise_()
            dialog.activateWindow()
            return dialog
        from .combat_overlay_position_dialog import CombatOverlayPositionDialog
        dialog = CombatOverlayPositionDialog(self)
        self._combat_position_dialog = dialog
        dialog.finished.connect(lambda _result, d=dialog: self._on_combat_position_dialog_finished(d))
        dialog.open()
        return dialog

    def _on_combat_position_dialog_finished(self, dialog) -> None:
        if getattr(self, "_combat_position_dialog", None) is dialog:
            self._combat_position_dialog = None
        dialog.deleteLater()

    def set_chat_translation(self, enabled: bool) -> None:
        self.ui_prefs.chat_translation = bool(enabled)
        self._chat_translator.reset()
        self.poller.set_chat_enabled(enabled)
        if enabled and not self._chat_translator.isRunning():
            self._chat_translator.start()
        if self._combat_overlay is not None:
            self._combat_overlay.clear_translations()
        self._chat_status = tr("已开启，等待外语消息") if enabled else tr("已关闭")
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def _on_chat_messages(self, revision: int, messages: list) -> None:
        if (not self.ui_prefs.chat_translation or revision != self.poller.chat_revision
                or self.battle.hud_closed):
            return
        for message in messages:
            if normalize_key(message.sender) != normalize_key(self.cfg.identity.my_nick):
                self._chat_translator.submit(message)

    def _on_radio_messages(self, messages, info):
        if not self.battle.hud_closed:
            changed = False
            for message in messages:
                if not message.enemy and message.channel.casefold() in ("team", "squad"):
                    changed |= self.roster.confirm_teammate(message.sender)
            if changed:
                self._roster_dirty = True
                if not self._map_locked:
                    self.map_view.resolve_teammate_deaths(self.roster.side_of_original, self._clock())
                self._tickets.resolve_deaths(self.roster.side_of_original)
                self._refresh_ticket_eta()
            current = self._live_maps.current
            level = current.public_level if current is not None and current.info == info else None
            self._radio_alerts.receive(messages, info, self._clock(), public_level=level)
            self.map_view.viewport().update()

    def _on_chat_translated(self, generation: int, message, translated: str) -> None:
        if (self.ui_prefs.chat_translation and generation == self._chat_translator.generation
                and not self.battle.hud_closed and self._combat_overlay is not None):
            self._combat_overlay.add_translation(message, translated)

    def _on_translation_status(self, generation: int, status: str, provider: str) -> None:
        if generation == self._chat_translator.generation and self.ui_prefs.chat_translation:
            from ..agent.translation_services import PROVIDERS
            label = tr(PROVIDERS[provider][0]) if provider in PROVIDERS else ""
            self._chat_status = tr(status, label)
            self._refresh_sidebar_settings()

    def _threat_alert(self, alert: NearbyDeathNotice | RampageNotice) -> None:
        """威胁告警落地: 状态栏文字 + 自定义音效(可空) + 悬浮窗横幅(游戏里看得见)。"""
        msg = alert.message
        self.statusBar().showMessage(f"⚠ {msg}", 8000)
        # 日志不记玩家昵称：连杀只记类型和次数
        if isinstance(alert, RampageNotice):
            log.info("威胁告警: %s ×%d", "连杀嘉奖" if alert.award else "连续击杀", alert.count)
        else:
            log.info("威胁告警: 附近队友连续阵亡 ×%d", alert.count)
        self._sfx.play()
        mirror = getattr(self, "phone_mirror", None)
        if mirror is not None and mirror.running:
            mirror.bus.push_threat(msg)
        show_popup = self.ui_prefs.nearby_death_popup or isinstance(alert, RampageNotice)
        if self._combat_overlay is not None and show_popup:
            self._combat_overlay.banner(alert, seconds=6.0)

    # ---------------- 面板显隐/折叠(界面偏好, 见 src/agent/uiprefs.py) ----------------
    def _apply_ui_prefs(self) -> None:
        for key, box in self.panels.items():
            box.set_collapsed(self.ui_prefs.collapsed(key), emit=False)
        self._sync_workspace_panels()
        self.roster.set_nation_assist(self.ui_prefs.nation_assist)
        self.roster_panel.set_nation_assist(self.ui_prefs.nation_assist)
        self.roster_panel.set_alive_only(self.ui_prefs.alive_only)
        self.roster_panel.set_highlight_killers(self.ui_prefs.highlight_killers)
        self.roster_panel.set_online_rating(self.ui_prefs.online_rating, self._ratings.rating)
        self.roster_panel.set_name_width(self.ui_prefs.roster_name_width)
        self.map_view.set_base_opacity(self.ui_prefs.map_base_opacity)
        self.map_view.settings.guard_circle = self.ui_prefs.guard_circle
        self.map_view.settings.teammate_trails = self.ui_prefs.teammate_trails
        self.map_view.settings.zone_candidates = self.ui_prefs.zone_candidates
        self.map_view.settings.teammate_deaths = self.ui_prefs.teammate_deaths
        self.map_view.settings.teammate_heading = self.ui_prefs.teammate_heading
        self.map_view.set_follow_zoom(self.ui_prefs.follow_zoom)
        self.map_view.set_fixed_crop(self.ui_prefs.fixed_crop)
        # 固定裁切优先；旧文件若同时为 true，按实际视角纠正内存偏好。
        self.map_view.set_follow_player(self.ui_prefs.follow_player and not self.ui_prefs.fixed_crop)
        self.ui_prefs.follow_player = self.map_view.settings.follow_player
        self.map_view.overlay.set_aircraft_tilt(self.ui_prefs.attitude_aircraft_tilt)
        self._apply_overlay_items()                      # 恢复叠加显示开关(并按载体类型取舍)
        self._sync_right_visibility()
        self._update_badges()

    def _on_alive_only(self, value: bool) -> None:
        self.ui_prefs.set_alive_only(bool(value))
        self._save_ui_prefs()
        self._update_badges()

    def _on_highlight_killers(self, value: bool) -> None:
        self.ui_prefs.highlight_killers = bool(value)
        self._save_ui_prefs()

    def _on_nation_assist(self, value: bool) -> None:
        """面板切换即生效; 偏好跨局保留, 但本局锁由 Roster 自己坚守。"""
        self.ui_prefs.nation_assist = bool(value)
        self.roster.set_nation_assist(bool(value))
        self._save_ui_prefs()
        self.roster_panel.set_roster(self.roster, self.cfg.identity.my_nick)
        self._update_badges()

    def _on_online_rating(self, value: bool) -> None:
        """联网评分开关：只保存开关本身；关掉时丢弃本局已查到的结果。"""
        self.ui_prefs.online_rating = bool(value)
        self._save_ui_prefs()
        self._ratings.reset()
        self._rating_notice = ""
        if value and not self._ratings.isRunning():
            self._ratings.start()
        self.roster_panel.set_online_rating(bool(value), self._ratings.rating)
        if value:
            self._request_online_ratings()
        self._update_rating_status()

    def _rating_request_names(self) -> list[str]:
        """只有在线、对局有效且名单里已有实际识别结果时才允许发起联网评分。"""
        if not self.ui_prefs.online_rating:
            return []
        if not self._online or self.battle.hud_closed or not self._ticket_battle_active:
            return []
        names = self.roster.display_names()
        if not names:
            return []
        if len(names) == 1 and self.roster.is_self_name(names[0]):
            stats = self.roster.stats(names[0])
            if stats.get("seen", 0) <= 1 and not stats.get("vehicles"):
                return []                           # 刚清空，仅预填了本人昵称
        return names

    def _request_online_ratings(self) -> bool:
        """两处发起联网评分的统一入口；返回本次是否有新昵称入队。"""
        names = self._rating_request_names()
        if not names or not self._ratings.request(names):
            return False
        self._update_rating_status()
        return True

    def _on_player_rated(self, generation: int, _key: str, _rating) -> None:
        if generation == self._ratings.generation and self.ui_prefs.online_rating:
            self._roster_dirty = True               # 下一次名单刷新时带上评级
            self._update_rating_status()

    def _on_rating_status(self, generation: int, text: str) -> None:
        if generation == self._ratings.generation:
            self._rating_notice = tr(text) if text else ""
            self._update_rating_status()

    def _update_rating_status(self) -> None:
        if not self.ui_prefs.online_rating:
            self.roster_panel.set_rating_status("")
            return
        text = self._ratings.summary()
        if self._rating_notice:
            text += " · " + self._rating_notice
        self.roster_panel.set_rating_status(text)

    def _on_roster_name_width(self, width: int) -> None:
        if 24 <= width <= 4096 and self.ui_prefs.roster_name_width != width:
            self.ui_prefs.roster_name_width = width
            self._roster_width_timer.start()

    def _on_battle_state(self, in_battle: bool) -> None:
        """`map_info.valid` 翻转 -> 离开战场(回大厅)或进入新的一局, 清识别池。

        这条专门补 time 判据的漏洞: 提前退出对局时旧局 time 可能只走到 90，
        新局时间起点可能更大，因此只检测时间回落会漏掉对局切换。
        """
        if self.battle.map_info_valid(in_battle):
            self._on_new_battle(self.battle.last_reason)
        if in_battle and not self.battle.hud_closed and self._awaiting_battle_map:
            self._awaiting_battle_map = False
            self._reset_game_task()
        self._ticket_battle_active = in_battle
        if not in_battle:
            self._reset_map_hint()
            self.map_view.set_ticket_eta(None)

    def _on_box_toggled(self, key: str, collapsed: bool) -> None:
        self.ui_prefs.set(key, collapsed=collapsed)
        self._save_ui_prefs()
        self._update_badges()

    def _set_panel_collapsed(self, key: str, collapsed: bool) -> None:
        box = self.panels.get(key)
        if box is None or box.is_collapsed() == bool(collapsed):
            return
        box.set_collapsed(collapsed)              # 经 toggled 信号落盘

    def _set_panel_visible(self, key: str, visible: bool) -> None:
        box = self.panels.get(key)
        if box is None:
            return
        self.ui_prefs.set(key, visible=visible)
        self._sync_workspace_panels()
        self._sync_right_visibility()
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def _sync_right_visibility(self) -> None:
        """顶部入口始终可用，面板全关后仍可进入设置恢复。"""
        self.right_widget.setVisible(True)

    def _toggle_sidebar(self, key: str) -> None:
        if key == "library":
            if self._library_mode:
                self.follow_game_map()
            else:
                self.open_map_library()
            return
        page = ("library" if self._library_mode else "live") if self._sidebar_page == key else key
        self._show_sidebar(page)

    def _back_to_workspace(self) -> None:
        if self._sidebar_page == "library":
            self.follow_game_map()
        else:
            self._show_sidebar("library" if self._library_mode else "live")

    def _end_edit_if_active(self):
        if self.map_view._connect_from or self.map_view._area_editor:
            self.map_view.end_editing()

    def _refresh_context(self) -> None:
        if not hasattr(self, "sidebar_back"):
            return
        mv = self.map_view
        self.map_title.set_title(map_name(self._scene) if self._scene else tr("等待地图"))
        if self._map_locked:
            state, tone = tr("离线规划"), "planning"
        elif not getattr(self, "_online", False):
            state, tone = tr("未连接游戏"), "waiting"
        elif mv._objs_stale or not mv._last_objs:
            state, tone = tr("等待实时数据"), "waiting"
        else:
            state, tone = tr("实时战况"), "live"
        self.context_badge.setText(state)
        self.reconnect_button.set_hot(not self._online and not self._map_locked)
        self.reconnect_button.set_label(
            tr("点击重新连接战雷战术接口(localhost:8111)") if not self._online
            else tr("刷新战况数据"))
        if self.context_badge.property("tone") != tone:
            self.context_badge.setProperty("tone", tone)
            self.context_badge.style().unpolish(self.context_badge)
            self.context_badge.style().polish(self.context_badge)
        if mv._area_editor:
            hint = (tr('编辑狙击扇形') if mv._area_editor.shape == 'sector'
                    else tr('绘制{0}', tr(AREA_TYPES[mv._area_editor.kind])))
        elif mv._connect_from:
            hint = tr("连线中")
        elif self._map_locked:
            hint = tr("离线编辑")
        elif mv.adaptive.active:
            hint = tr("自适应已暂停" if mv.adaptive.paused else "空地自适应")
        elif mv.fixed_crop:
            hint = tr("固定裁切" if mv.fixed_crop_active() else "固定裁切 · 等待网格数据")
        elif mv.follow_paused:
            hint = tr("跟随已暂停 · 下局恢复")
        elif mv.settings.follow_player:
            hint = tr("跟随玩家")
        else:
            hint = tr("手动视角")
        self.context_hint.setText(hint)
        page = getattr(self, "_sidebar_page", "live")
        self.sidebar_back.set_label(tr("返回游戏") if page == "library" else
                                  tr("返回规划") if self._library_mode else
                                  tr("当前战况") if page == "live" else tr("返回战况"))
        self.sidebar_back.setEnabled(page != "live" or self._library_mode)
        mirror = getattr(self, "phone_mirror", None)
        self.sidebar_buttons["phone"].set_indicator(bool(mirror and mirror.running))
        self.sidebar_buttons["phone"].set_label(tr("手机显示 · 已开启") if mirror and mirror.running else tr("手机显示"))

    def _show_sidebar(self, key: str) -> None:
        if key != "library" and "library" in self.sidebar_pages:
            self.sidebar_pages["library"].analysis.setChecked(False)
        if key == "live":
            page = self.live_scroll
        else:
            created = key not in self.sidebar_pages
            if created:
                if key == "library":
                    from .map_library import MapLibrarySidebar
                    page = MapLibrarySidebar(self)
                    page.editor.map_chosen.connect(
                        lambda scene, index, editor=page.editor:
                        self.choose_map(scene, index, difficulty=editor.task_mode.currentData(),
                                        zone_variant=editor.zone_variant()))
                elif key == "phone":
                    from .phone_panel import PhonePanel
                    page = PhonePanel(self)
                else:
                    from .sidebar_settings import SidebarSettings
                    page = SidebarSettings(self, key)
                self.sidebar_pages[key] = page
                if key in ("library", "phone"):
                    scroll = QScrollArea()
                    scroll.setWidgetResizable(True)
                    scroll.setWidget(page)
                    self.sidebar_scrolls[key] = scroll
                    self.sidebar_stack.addWidget(scroll)
                else:
                    self.sidebar_stack.addWidget(page)
            page = self.sidebar_pages[key]
            if key != "library" or not created:
                page.refresh()
        scheme_box = self.panels["schemes"]
        if key == "library":
            page.layout().insertWidget(0, scheme_box)
            scheme_box.setVisible(True)
        elif key == "live":
            self.right_vbox.insertWidget(2, scheme_box)
        self.sidebar_stack.setCurrentWidget(self.sidebar_scrolls.get(key, page))
        self._sidebar_page = key
        self._sync_workspace_panels()
        for name, button in self.sidebar_buttons.items():
            button.setChecked(name == key)
        self._refresh_context()

    def _refresh_sidebar_settings(self) -> None:
        for key, page in self.sidebar_pages.items():
            if key != "library":
                page.refresh()

    def _save_ui_prefs(self) -> None:
        self.ui_prefs.save(self.data_root)        # 写不进去也不影响使用(内部静默)

    def set_interface_language(self, target: str) -> bool:
        target = normalize_language(target)
        previous = self.ui_prefs.language
        self.ui_prefs.language = target
        if self.ui_prefs.save(self.data_root) is None:
            self.ui_prefs.language = previous
            self.statusBar().showMessage(tr("无法保存界面语言。"), 6000)
            return False
        if target != language():
            self.statusBar().showMessage(tr("语言已保存，重新打开终端后生效。"), 10000)
        return True

    def _on_overlay_items(self, *_args) -> None:
        """勾选的是飞机读数偏好，隐藏整组时也不丢失用户选择。"""
        items = sorted(self.map_view.overlay_items())
        self.ui_prefs.set_overlay_items(items)
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def set_attitude_aircraft_tilt(self, enabled: bool) -> None:
        self.ui_prefs.attitude_aircraft_tilt = bool(enabled)
        self.map_view.overlay.set_aircraft_tilt(enabled)
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def set_ticket_eta_visible(self, enabled: bool) -> None:
        self.ui_prefs.show_ticket_eta = bool(enabled)
        self._save_ui_prefs()
        self._refresh_ticket_eta()

    def set_live_map_mode(self, device: str, mode: str) -> None:
        key = {"desktop": "desktop_map_mode", "phone": "phone_map_mode"}[device]
        if mode not in MAP_MODES or getattr(self.ui_prefs, key) == mode:
            return
        setattr(self.ui_prefs, key, mode)
        self._save_ui_prefs()
        if device == "desktop":
            self._refresh_live_map_choice()
        if self.phone_mirror.running:
            self.phone_mirror.capture()

    # ---------------- 载具读数只对已确认的飞机显示 ----------------
    def _set_vehicle_kind(self, kind: str) -> None:
        """仅 Player 的 aircraft 类型可开启仪表，与地图分类和战斗模式无关。"""
        if kind != "air":
            self._aircraft_at = float("-inf")
        if kind in ("air", "ground"):
            self._live_maps.vehicle = kind
        if kind == self._veh_kind:
            return
        if self._veh_kind == "air":
            self._att_raw = self._st_sample = None
            self._att_vehicle = ""
            self._att_est.reset()
        self._veh_kind = kind
        # 空帧/换图期间保留飞机限制，直到本人载具重新确认，避免视角突然放大。
        if kind != "unknown":
            self.map_view.set_aircraft_active(kind == "air")
        self._apply_overlay_items()

    def _update_vehicle_kind(self, objs) -> None:
        me = next((o for o in objs if o.is_player), None)
        if me is None and self._clock() - self._aircraft_at <= LIVE_FRAME_SEC:
            return  # 观战切帧可能暂缺 Player，短暂沿用上次确认的飞机类型。
        kind = str(getattr(me, "type", "") or "").lower()
        if kind == "aircraft":
            self._aircraft_at = self._game_objects_at
        self._set_vehicle_kind("air" if kind == "aircraft" else
                               "ground" if kind.startswith("ground") else
                               "other" if kind and kind != "unknown" else "unknown")

    def _apply_overlay_items(self) -> None:
        """只恢复飞机偏好；旧地面偏好/auto_by_vehicle 不再绕过飞机限制。"""
        air = self.ui_prefs.overlay_items
        if air is None:
            air = [str(x) for x in (self.cfg.attitude.show or ("attitude",))]
        self.map_view.set_overlay_items(air)
        self.map_view.overlay.set_flight_active(self._veh_kind == "air" and not self._map_locked)
        self._refresh_sidebar_settings()

    def panel_menu_entries(self) -> list[tuple[str, str, bool]]:
        """侧边栏面板设置项；旧 maps 偏好保留兼容，地图库使用独立入口。"""
        return [(k, tr(PANEL_LABELS[k]), self.ui_prefs.visible(k)) for k in self.panels]

    def _set_panel_count(self, key: str, summary: str, count: str, detail: str = "") -> None:
        box = self.panels[key]
        box.set_badge(summary)
        box.header.setToolTip(detail)
        index = self._workspace_tab_indices[key]
        self.workspace_tabs.setTabToolTip(index, "\n".join(filter(None, (box.header.text(), detail))))
        badge = self.workspace_tabs.tabButton(index, QTabBar.ButtonPosition.RightSide)
        if badge.text() != count:
            badge.setText(count)
            badge.adjustSize()
            self.workspace_tabs.updateGeometry()

    def _update_badges(self) -> None:
        """折起来也看得见"刚刚发生了多少事" —— 只挂计数, 不展开面板。"""
        events = self.event_panel.row_count()
        self._set_panel_count("events", tr('{0} 条', events), str(events))
        names = self.roster.display_names()
        if self.roster_panel.alive_only():          # 以面板实际状态为准(而不是偏好副本)
            # 勾了"隐藏已离场"时, 徽章要把"看到几个/总共几个"一起说清, 免得以为列表坏了
            left = sum(1 for n in names if self.roster.status_of(n) == "left")
            visible = len(names) - left
            self._set_panel_count("roster", tr('{0}/{1} 人 · 隐藏离场', visible, len(names)), f"{visible}/{len(names)}")
        else:
            self._set_panel_count("roster", tr('{0} 人', len(names)), str(len(names)))

    # ---------------- Poller slots ----------------
    def _on_map(self, img, scene):
        self._reset_map_hint()
        scene = mapimg.resolve_scene(self.data_root, scene)
        self._game_image = (img, scene)
        self._game_image_info = self._map_info
        public_level = mapimg.read_meta(self.data_root, scene).get("public_level") if scene else None
        self._live_maps.set_image(img, scene, self._game_image_info, public_level)
        if scene is not None and scene != self._game_scene:
            self._on_scene(scene)
        if self._map_locked:
            return                                # 手动选图(离线规划)中: 别让游戏的图顶掉
        if self._live_maps.current is not None or self.ui_prefs.desktop_map_mode not in ("follow", "adaptive"):
            self._show_preferred_map()
            return
        self._show_game_scene(scene)
        if not self._map_locked:
            self.map_view.set_air_map_active(False)
            self._load_desktop_image(img, self._game_image_info)

    def _load_desktop_image(self, img, info=None, public_level=None):
        self.map_view.set_scene_name(self._scene)
        self.map_view.load_image(img, new_scene=self._display_image_scene != self._scene,
                                 map_info=info, public_level=public_level)
        self._display_image_scene = self._scene
        self._set_heatmap_target(self._scene, info, public_level=public_level)
        self._refresh_context()

    def _show_preferred_map(self):
        if self._map_locked:
            return None
        mode = self.ui_prefs.desktop_map_mode
        target = self._live_maps.select(mode, self._veh_kind)
        if target is None:
            self.map_view.adaptive.clear(restore=True)
            if mode not in ("follow", "adaptive"):
                if self._desktop_live_map is not None:
                    self._desktop_live_map.player_trails["desktop"] = self.map_view.player_trail_snapshot()
                if self._scene is not None:
                    self._show_game_scene(None)
                if not self._map_locked:
                    self._desktop_live_map = None
                    self.map_view.set_air_map_active(mode == "air")
                    self.map_view.show_waiting_for_map(tr("等待本局所选地图 · 可在游戏内切图一次"))
                    self._set_heatmap_target()
            elif self._desktop_live_map is None:
                self.map_view.set_air_map_active(False)
            return None
        if target is not self._desktop_live_map or self._scene != target.scene:
            old = self._desktop_live_map
            geometry_changed = (old is not None and (
                old.kind != target.kind or map_geometry(old.info) != map_geometry(target.info)))
            switched = target.scene != self._scene or geometry_changed
            if switched:
                if old is not None:
                    old.player_trails["desktop"] = self.map_view.player_trail_snapshot()
                self._show_game_scene(target.scene, target.task, force=geometry_changed)
            if self._map_locked:
                return None
            self._desktop_live_map = target
            self.map_view.set_air_map_active(target.kind == "air")
            self._load_desktop_image(target.image, target.info, target.public_level)
            if switched:
                self.map_view.restore_player_trail(target.player_trails.get("desktop"))
        ground = self._live_maps.adaptive_ground(mode, target, self._veh_kind, self.roster)
        self.map_view.adaptive.configure(target, ground)
        return target

    def _refresh_live_map_choice(self):
        if self._map_locked:
            return
        target = self._show_preferred_map()
        fresh = self._clock() - self._game_objects_at <= LIVE_FRAME_SEC
        if target is not None:
            if target is self._live_maps.current:
                frame = self._game_objects if fresh and self._game_objects_map is target else []
                self._render_game_objects(frame, remember=False)
            else:
                self._render_projected_objects(self._live_maps.projected(target, self._clock(), LIVE_FRAME_SEC))
        elif self.ui_prefs.desktop_map_mode in ("follow", "adaptive") and self._game_image:
            image, scene = self._game_image
            self._show_game_scene(scene)
            if not self._map_locked:
                self.map_view.set_air_map_active(False)
                self._load_desktop_image(image, self._game_image_info)
                self._render_game_objects(self._game_objects if fresh else [])

    def _on_map_info(self, mi: MapInfo):
        self._map_info = mi
        if mi.valid and mi.hud_type == 1:
            self._live_maps.ground_battle = True
        current = self._live_maps.current
        if (mi.valid and current is not None and mi.hud_type == current.info.hud_type
                and mi.map_generation == current.info.map_generation
                and map_geometry(mi) == map_geometry(current.info)):
            current.info = mi
            self._game_image_info = mi
            if not self._map_locked and current is self._desktop_live_map:
                self.map_view.set_map_info(mi)
        if mi.valid:
            width_km = (mi.map_max[0] - mi.map_min[0]) / 1000
            height_km = (mi.map_max[1] - mi.map_min[1]) / 1000
            self.statusBar().showMessage(
                tr('战场 {0:.1f}×{1:.1f} km，网格 {2:.0f} m', width_km, height_km, mi.grid_steps[0]),
                5000,
            )

    def _on_indicators(self, att) -> None:
        """姿态交给叠加层；顺便把 `vehicle`(=/indicators 的 type) 喂给载具识别当"我开的是什么"。

        文案里通常根本没有我自己的载具（除非我参与击杀/被击落），所以本人载具得靠遥测补。
        """
        if att is None or not att.valid:
            return  # 暂缺仪表帧时保留上次读数，由时效检查统一清理。
        self._att_raw = att
        self._att_rx = self._clock()
        vehicle = att.vehicle
        if vehicle != self._att_vehicle:      # 换机型: 估算历史(罗盘窗口)不能跨机沿用
            self._att_vehicle = vehicle
            self._att_est.reset()
        self._apply_attitude()
        if self.roster.set_self_vehicle(getattr(att, "vehicle", None)):
            self._roster_dirty = True
            if self._tiers.session.fingerprints and not self._tier_timer.isActive():
                self._tier_timer.start()


    def _apply_attitude(self) -> None:
        """把原始姿态 + /state 一起交给估算器；有真地平仪时它是直通。

        两路数据各自有到达时间：任何一路断流超过 2 s，就当作没有，
        不许拿旧 heading 配新 state 拼出一个"看起来很实时"的假姿态。
        """
        now = self._clock()
        att_raw = self._att_raw if now - self._att_rx <= LIVE_FRAME_SEC else None
        st = self._st_sample if now - self._st_rx <= LIVE_FRAME_SEC else None
        self.map_view.set_attitude(self._att_est.update(att_raw, st, now))


    def _remember_map_kind(self, objs, scene=None) -> None:
        """依据当前地图的可见跑道更新自动分类，手动分类始终优先。"""
        from ..agent import mapimg
        scene = scene or self._scene
        if not scene:
            return
        if not mapimg.map_cache_path(self.data_root, scene).is_file():
            return  # 底图尚未成功下载时，禁止用类型元数据造空目录。
        kind = mapimg.guess_kind(objs)
        if kind == "unknown":
            return
        key = (scene, kind)
        if getattr(self, "_scene_kind", None) == key:
            return                       # 同一局同一张图只判一次, 不做每帧读盘
        mapimg.remember_auto_kind(self.data_root, scene, kind)
        self._scene_kind = key

    def _render_game_objects(self, objs, *, remember=True) -> None:
        """把一帧游戏地图对象画到地图上（含"这一帧没有数据"的三种情形）。

        游戏在**部署界面 / 阵亡等待界面**对 `/map_obj.json` 返回 **200 + 0 字节**，
        `poller` 里 `r.json()` 抛异常被 `except Exception: pass` 吞掉 ⇒ 这一帧根本没有对象。
        此时:
          1. 有上一帧 ⇒ 保留(淡显), 不清空 —— 至少还看得见自己最后位置和占领区;
          2. 没有上一帧(刚启动/刚换图) ⇒ 用**缓存**的占领区+出生点(淡显), 不让地图空着。
        """
        objs = list(objs or ())
        if self._map_locked:
            return
        if objs:
            self._cache_display_scene = None
            self._sync_zone_respawn_seconds()
            self.map_view.set_map_objects(objs, ground_battle=self._live_maps.ground_battle)
            self.map_view.resolve_teammate_deaths(self.roster.side_of_original, self._clock())
            if remember:
                self._remember_map_kind(objs)
                self._remember_statics(objs)
            self._last_live_at = self._clock()
            return
        # 没有实时帧: 上一帧先淡显保留一会儿(阵亡/部署界面常常几秒钟), 但**不能一直留着** ——
        # 几分钟前的敌人图标当实时情报用是误导。超过 STALE_HOLD_SEC 就只留缓存的静态要素，
        # 同时单独保留当前局战区残影、倒计时及过期撤销；缓存/重绘不算实时采样。
        self.map_view.expire_zone_ghosts(self._clock())
        fresh_enough = self.map_view.last_objects() and (
            self._clock() - self._last_live_at <= STALE_HOLD_SEC)
        if fresh_enough:
            self.map_view.set_map_objects([])        # 内部: 保留上一帧 + 淡显
            return
        scene = self._scene or self._game_scene
        if scene is not None and self._cache_display_scene == scene:
            return                              # 缓存已显示，不在每个空帧重复读盘/重建
        if self.map_view.last_objects():
            self.map_view.clear_objects(keep_zone_ghosts=True, now=self._clock())
        cached = mapstatics.load(self.data_root, self._scene or self._game_scene)
        self._cache_display_scene = scene
        if cached:
            self.map_view.set_map_objects(cached, record_tracks=False, stale=True)
            self.statusBar().showMessage(tr("暂无实时地图数据：显示缓存的占领区 / 出生点"), 3000)
        else:
            # 连缓存都没有(新图 + 还没在对局里见过实时帧): 至少在视口里说清楚在等什么
            self.map_view.set_map_objects([], record_tracks=False)

    def _sync_zone_respawn_seconds(self) -> None:
        source = getattr(self._game_task, "source", None)
        self.map_view.set_zone_respawn_seconds(respawn_seconds_for_source(source))

    def _render_projected_objects(self, objects):
        if objects is not None and not objects:
            # 一帧有效，但所有对象都在这个底图之外。
            self.map_view.clear_objects()
            self._last_live_at = self._clock()
        else:
            self._render_game_objects(objects, remember=False)

    def _expire_game_objects(self) -> None:
        self._refresh_ticket_eta()
        now = self._clock()
        vehicle_at = self._aircraft_at if self._veh_kind == "air" else self._game_objects_at
        if now - vehicle_at > LIVE_FRAME_SEC:
            self._set_vehicle_kind("unknown")
        attitude_expired = self._att_raw is not None and now - self._att_rx > LIVE_FRAME_SEC
        state_expired = self._st_sample is not None and now - self._st_rx > LIVE_FRAME_SEC
        if attitude_expired:
            self._att_raw = None
        if state_expired:
            self._st_sample = None
            self.map_view.set_telemetry(None)
        if attitude_expired or state_expired:
            self._apply_attitude()
        if (not self._map_locked and now - self._last_live_at > LIVE_FRAME_SEC
                and (self._scene is not None or self.ui_prefs.desktop_map_mode in ("follow", "adaptive"))):
            self._render_game_objects([])
        self._update_map_hint(now)

    def _reset_map_hint(self) -> None:
        self._map_hint_after = self._clock()
        self.map_data_hint = ""
        self.map_view.set_map_data_hint("")

    def _update_map_hint(self, now: float) -> None:
        # 仅看 8111 的原始请求结果。缓存图标、跨图投影和离线预览均不能证明接口正常或异常。
        snap = self.poller.map_objects_snapshot
        hint = ""
        if (self._online and self._ticket_battle_active and not self.battle.hud_closed
                and self._game_image is not None
                and snap.missing_since is not None and now - snap.at <= MAP_REQUEST_GAP_SEC):
            elapsed = snap.at - max(self._map_hint_after, snap.missing_since)
            vehicle = ((self._st_sample is not None and now - self._st_rx <= LIVE_FRAME_SEC)
                       or (self._att_raw is not None and now - self._att_rx <= LIVE_FRAME_SEC
                           and self._att_raw.vehicle and not self._att_raw.vehicle.startswith("dummy_")))
            # 部署和阵亡等待也会返回空响应。缺少载具遥测时只为整局从未收到对象的情况兜底。
            if not vehicle:
                self._last_no_vehicle_at = now
            if ((elapsed >= MAP_HINT_SEC and snap.at - self._last_no_vehicle_at >= MAP_HINT_SEC)
                    or (not self._had_live_objects and elapsed >= MAP_HINT_NO_VEHICLE_SEC)):
                hint = tr("8111 未返回实时出生点和玩家位置\n若已出击仍看不到位置，请重启战雷客户端")
        self.map_data_hint = hint
        self.map_view.set_map_data_hint(hint if not self._map_locked and self.map_view._base is not None else "")

    def _remember_statics(self, objs, scene=None) -> None:
        """把占领区/出生点/我的位置缓存下来（只有变化时才写盘）。"""
        scene = scene or self._scene or self._game_scene
        if not scene:
            return
        items = mapstatics.extract(objs)
        fp = mapstatics.fingerprint(items)
        if not fp or self._statics_fp.get(scene) == fp:
            return
        try:
            if mapstatics.remember(self.data_root, scene, objs):
                self._statics_fp[scene] = fp
            else:
                self._statics_fp[scene] = fp          # 内容没变(或没有静态要素): 记下指纹别再算
        except OSError:                                # 落盘失败不该影响实时显示
            log.warning("缓存地图静态要素失败: %s", scene, exc_info=True)

    def _on_map_objects(self, objs, checked=True):
        objs = list(objs or ())
        if objs:
            self._had_live_objects = True
            if self.map_data_hint:
                self._reset_map_hint()
        if (objs and self._live_maps.current is None and self._game_image is not None
                and self._game_image_info == self._map_info and self._game_image[1] == self._game_scene):
            public_level = mapimg.read_meta(self.data_root, self._game_scene).get("public_level")
            self._live_maps.set_image(*self._game_image, self._game_image_info, public_level)
        source = self._live_maps.current
        self._live_maps.observe(objs, checked, self._clock())
        self._game_objects = objs
        self._game_objects_map = source
        self._game_objects_scene = self._game_scene
        self._game_objects_at = self._clock() if objs else -1e9
        ground_hud = self._map_info is not None and self._map_info.hud_type == 1
        if (self._ticket_battle_active and not self.battle.hud_closed and self._game_scene is not None
                and (ground_hud or any(obj.type == "respawn_base_tank" for obj in objs))
                and self._tickets.observe(objs, self._game_objects_at)):
            self._ticket_scene = self._game_scene
            self._refresh_ticket_eta()
        if objs and self._game_scene and self._game_task is None and not self._awaiting_battle_map:
            candidate = task_layout.recognize(objs, self._live_task_catalog())
            if candidate is not None and candidate == self._task_candidate:
                self._game_task = candidate
                if source is not None:
                    source.task = candidate
                self._apply_live_task()
            self._task_candidate = candidate
        self._update_vehicle_kind(objs)           # 必须先判本人载具，再按类型刷新地图
        old_target = self._desktop_live_map
        target = self._show_preferred_map()
        display_objects = objs
        if source is not None:
            if objs and checked:
                self._remember_map_kind(objs, source.scene)
                self._remember_statics(objs, source.scene)
            if target is not source:
                display_objects = self._live_maps.projected(target, self._clock(), LIVE_FRAME_SEC)
            if target is source:
                self._render_game_objects(objs, remember=False)
            elif target is not None and (checked or not objs or target is not old_target):
                self._render_projected_objects(display_objects)
        elif self.ui_prefs.desktop_map_mode in ("follow", "adaptive"):
            self._render_game_objects(objs)
        # 地图上的友/敌单位数: 用来解释"文案识别到的人数"为什么和局内人数不一致
        friend = sum(1 for o in objs if getattr(o, "side", "") == "friend" and o.x is not None)
        enemy = sum(1 for o in objs if getattr(o, "side", "") == "enemy" and o.x is not None)
        self.roster_panel.set_map_counts(friend, enemy)
        if self.battle.hud_closed:
            return
        # 击杀↔图标消失关联的帧 feed: 只数"单位"(口径与 map_view 一致:
        # 排除线段/占领区/出生点/我自己), 友军计数是它的主证据
        def _is_unit(o) -> bool:
            return (o.x is not None and not o.is_segment and not o.is_player
                    and o.type != "capture_zone" and o.icon != "capture_zone"
                    and not o.type.startswith("respawn_base"))
        if objs:
            self._killcorr.feed_frame(
                sum(1 for o in objs if _is_unit(o) and o.side == "friend"), now=self._clock())
        # 威胁告警①: 附近队友连续阵亡(友方单位图标在我警戒半径内消失)
        # frame_alive: 帧里还有别的对象(比如我自己)时, 友方列表空 = 真没了, 不是打嗝
        if source is not None and target is not source and not checked and objs:
            return  # 投影帧未更新，避免用同一批位置重复判定附近队友变化
        display_objects = display_objects or []
        me_xy = next(((o.x, o.y) for o in display_objects if o.is_player and o.x is not None), None)
        notice = self._nearby.feed(
            [(o.x, o.y, o.type) for o in display_objects if _is_unit(o) and o.side == "friend"],
            me_xy, now=self._clock(), frame_alive=bool(display_objects))
        if notice:
            self._threat_alert(notice)
        if not (self.map_view._area_editor or self.map_view._connect_from):
            # 每秒 8 帧：只在状态栏空闲或正显示对象数时写，别把其他提示（新局、告警、改名等）冲掉。
            bar = self.statusBar()
            current = bar.currentMessage()
            if not current or current.startswith(tr('对象: {0}', "")):
                bar.showMessage(tr('对象: {0}', len(objs)), 2000)

    def _refresh_ticket_eta(self) -> None:
        seconds = None
        tracking = (self._ticket_battle_active and not self._ticket_mission_finished
                    and self._ticket_scene is not None and self._ticket_scene == self._game_scene)
        if tracking:
            now = self._clock()
            if self._game_objects_scene == self._game_scene and now - self._game_objects_at <= LIVE_FRAME_SEC:
                self._tickets.update_population(
                    estimate_population(_StrongSideRoster(self.roster), self._game_objects), now)
            if self.ui_prefs.show_ticket_eta and not self._map_locked:
                seconds = self._tickets.seconds_left(now)
        self.map_view.set_ticket_eta(seconds)

    def _on_mission_status(self, status: str) -> None:
        if self.battle.mission_status(status):
            self._on_new_battle(self.battle.last_reason)
        if status in FINISHED_MISSION_STATUSES:
            self._ticket_mission_finished = True
            self.map_view.set_ticket_eta(None)
        elif status in ("running", "in_progress"):
            self._ticket_mission_finished = False
            self._refresh_ticket_eta()

    def _on_hud_events(self, evs):
        # 先吸收进 roster 建边, 再分类: 这样同一批里的击杀也能立刻参与阵营染色
        # 边界常落在**批内**(首包混着上一局的尾巴), 所以只吸收切点之后的事件。
        evs = list(evs or ())
        parsed = [parse_line(e.msg) for e in evs]
        rows = []
        for event, line in zip(evs, parsed):
            signal = line.kind if line else ""
            if signal == "quit" and self.roster.is_self_name(line.subject):
                signal = SELF_QUIT
            rows.append((event.time, signal))
        cut, changed = self.battle.scan_hud(rows)
        if changed:
            self._on_new_battle(self.battle.last_reason)
        evs = evs[cut:]
        if not evs:
            return
        if self.roster.absorb_events(evs):
            self._roster_dirty = True
            self.roster.ground_battle |= self._live_maps.ground_battle
            self._tiers.session.observe(evs, parsed[cut:])
            if not self._tier_timer.isActive():
                self._tier_timer.start()
        # 每次阵亡只在收到这批文案时换算一次本地时间，后续文案不能移动它的观测窗口。
        now = self._clock()
        latest_time = max((float(e.time) for e in evs
                           if getattr(e, "time", None) and isfinite(float(e.time))), default=0.0)
        track_deaths = self.map_view.settings.teammate_deaths and not self._map_locked
        streaks_enabled = self.ui_prefs.rampage_alerts
        streak_inputs: list[tuple[float, CombatEvent]] = []
        for e, ev in zip(evs, parsed[cut:]):
            if ev is None:
                continue
            timestamp = float(getattr(e, "time", 0.0) or 0.0)
            if name := ev.player_death_name:
                at = now - (latest_time - timestamp)
                self._killcorr.record_death(name, timestamp, at)
                if track_deaths:
                    self.map_view.queue_teammate_death(name, timestamp, at)
            if ev.kind == "award" and ev.award_streak and streaks_enabled:
                streak_inputs.append((timestamp, ev))
            if self._ticket_battle_active:
                if ev.kind == "kill" and ev.is_pair and ev.victim_is_player:
                    self._tickets.record_death(ev.victim, timestamp)
                elif ev.kind == "crashed":
                    self._tickets.record_death(ev.subject, timestamp)
            # 票数阵亡已经吃过这一条, 这里再过滤连杀: 打导弹/AI/任务目标/自击都不是真人击杀。
            if not ev.is_player_kill:
                continue
            dk = (player_key(ev.actor), player_key(ev.victim), timestamp)
            if dk in self._corr_seen:
                continue                        # 真机同一次击杀会发两条文案
            self._corr_seen.add(dk)
            if streaks_enabled:
                streak_inputs.append((timestamp, ev))
        if track_deaths:
            self.map_view.resolve_teammate_deaths(self.roster.side_of_original, now)
        self._tickets.resolve_deaths(self.roster.side_of_original)
        self._refresh_ticket_eta()
        # 按局内时间合并两个来源。同秒先吃击杀，再消化对应嘉奖。
        for timestamp, ev in sorted(streak_inputs, key=lambda item: (item[0], item[1].kind == "award")):
            if ev.kind == "award":
                notice = self._rampage.feed_award(ev.subject, ev.subject_vehicle, ev.award_name,
                                                  ev.award_streak, timestamp)
            else:
                notice = self._rampage.feed_kill(ev.actor, ev.actor_vehicle, ev.victim, timestamp)
            if notice:
                self._threat_alert(notice)
        if self._killcorr.has_pending and not self._killcorr_timer.isActive():
            self._killcorr_timer.start()
        items, rings = build_feed(evs, self.roster, self.map_view.settings, seen=self._feed_seen)
        if len(self._feed_seen) > 1000:
            self._feed_seen = set(sorted(self._feed_seen)[-500:])
        if items:
            self.event_panel.add_items(items)
        # 交战车型速览(悬浮窗): 我打人/人打我且**未死亡**的伤害文案(重创/引燃/击伤…), 带对方车型
        if self._combat_overlay is not None and self.ui_prefs.combat_overlay_rows:
            for it in items:
                if it.kind == "damage" and it.category in ("self_action", "self_victim"):
                    self._combat_overlay.add_damage(it)
        by_id = {it.id: it for it in items}
        for e in (() if self._map_locked else rings):
            it = by_id.get(getattr(e, "id", 0))
            self.map_view.mark_my_death(it.display if it else tr("我被击落"))
        self._announce(self.alerts.on_feed(items), log_as="你被击落")
        self._update_badges()                   # 面板折着也要能看见"又来了几条"

    def _flush_kill_judgments(self) -> None:
        """等地图帧到齐后，补充能对应到具体受害者的友军阵亡线索。"""
        now = self._clock()
        victims = self._killcorr.friendly_deaths(
            lambda name: self.roster.side_of(name, confirmed_only=True), now=now)
        changed = False
        for victim in victims:
            changed |= self.roster.pin_camp(victim, 1)
        if changed:
            self._roster_dirty = True
            if not self._map_locked:
                self.map_view.resolve_teammate_deaths(self.roster.side_of_original, now)
            self._tickets.resolve_deaths(self.roster.side_of_original)
            self._refresh_ticket_eta()
        if self._killcorr.has_pending:
            self._killcorr_timer.start()

    def _on_state(self, st):
        sample = parse_state(st)
        if sample.valid:
            self._st_sample = sample
            self._st_rx = self._clock()
            self.map_view.set_telemetry(sample)
            self._apply_attitude()
        self._announce(self.alerts.on_state(st))

    def _announce(self, reasons, log_as: str | None = None) -> None:
        """在状态栏显示文字告警。log_as：原文带玩家昵称时，日志里只记告警类型。"""
        for msg in reasons or ():
            self.statusBar().showMessage(f"⚠ {msg}", 6000)
            log.info("告警: %s", log_as or msg)   # log_as: 原文带昵称时只记类型

    # ---------------- 载具识别(仅本局) ----------------
    def _tick_roster(self):
        self._request_online_ratings()
        if self._roster_dirty:
            self._roster_dirty = False
            self.roster_panel.set_roster(self.roster, self.cfg.identity.my_nick)
            self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
            self._update_badges()

    def _save_tiers(self):
        self._tier_timer.stop()
        try:
            saved = self._tiers.save(self.roster)
            if saved and self._tier_dialog is not None and self._tier_dialog.isVisible():
                self._tier_dialog.reload()
        except Exception:
            log.exception("Saving battle tiers")
            self.statusBar().showMessage(tr("分房统计保存失败，请检查数据目录。"), 6000)

    def _show_tiers(self):
        from .tier_dialog import TierDialog
        from ..agent.client import local_replays
        self._save_tiers()
        try:
            self._tiers.reconcile(self.roster.my_nick, local_replays(self.cfg.config_blk_path))
        except Exception:
            log.warning("Replay mode check failed", exc_info=True)
        if self._tier_dialog is None:
            self._tier_dialog = TierDialog(self._tiers, self.roster.my_nick, self, self.ui_prefs.tier_arcade)
            self._tier_dialog.rule_changed.connect(self._set_tier_rule)
            self._tier_dialog.corrected.connect(self._tier_corrected)
        self._tier_dialog.reload()
        self._tier_dialog.show()
        self._tier_dialog.raise_()
        self._tier_dialog.activateWindow()

    def _set_tier_rule(self, arcade):
        self.ui_prefs.tier_arcade = self.roster.arcade = arcade
        self._save_ui_prefs()
        self._roster_dirty = True
        self._save_tiers()

    def _tier_corrected(self, key, mode):
        if self._tiers.session.row == key:
            self.roster.mode_override = mode
            self._roster_dirty = True

    def _fresh_roster(self, *, new_battle: bool = True) -> None:
        self._save_tiers()
        if new_battle:
            self._tiers.session = Session()
        translator = getattr(self, "_chat_translator", None)
        if translator is not None:
            translator.reset()
        ratings = getattr(self, "_ratings", None)
        if ratings is not None:
            ratings.reset()                          # 联网评分只属于本局
            self._rating_notice = ""
        if self._combat_overlay is not None:
            self._combat_overlay.clear()
        mirror = getattr(self, "phone_mirror", None)
        if mirror is not None and mirror.running:
            mirror.bus.reset_battle()
        # 新局保留开关偏好但重置本局锁; 同一局内"清空名单"必须把锁带过去。
        locked = False if new_battle else bool(getattr(self.roster, "nation_locked", False))
        self.roster = Roster(my_nick=self.cfg.identity.my_nick,
                             nation_assist=self.ui_prefs.nation_assist)
        self.roster.arcade = self.ui_prefs.tier_arcade
        self.roster.set_nation_locked(locked)
        # 击杀↔图标关联也随之一并清空(本局内存, 不跨局)
        self._killcorr.reset()
        self._killcorr_timer.stop()
        self._corr_seen.clear()
        # 威胁告警同理: 死亡帧史/连杀史/冷却全部归零(本局内存, 不跨局)
        self._nearby.reset()
        self._rampage.reset()
        self._roster_dirty = False
        self.roster_panel.set_roster(self.roster, self.cfg.identity.my_nick)
        self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
        self._update_badges()
        if getattr(self, "_ratings", None) is not None:
            self._update_rating_status()

    def _export_roster(self):
        """只导出人读的 txt(识别结果不再落盘累积)。"""
        try:
            self.roster_dir.mkdir(parents=True, exist_ok=True)
            out = self.roster_dir / "roster_latest.txt"
            out.write_text(self.roster.to_text(), encoding="utf-8")
            self.statusBar().showMessage(tr('已导出 {0}', out), 8000)
            QMessageBox.information(self, tr("导出本局载具识别"), str(out))
        except Exception:
            log.exception(tr("导出失败"))

    def _clear_roster(self):
        if QMessageBox.question(self, tr("确认"), tr("清空本局的载具识别？（不影响标点方案）")) != QMessageBox.Yes:
            return
        self._fresh_roster(new_battle=False)

    def _create_poller(self, prev: "Poller | None" = None) -> None:
        """建一个轮询线程并接线。启动和"刷新重连"共用这一处, 免得两边漏信号。

        在线刷新时接管旧线程的 HUD/聊天游标: 旧线程已经把这批事件送过 UI 了,
        新线程从零开始会把本局历史重播一遍(名单、击毁、提示板都会被二次消费)。
        """
        self.poller = Poller(self.cfg, self.data_root, self)
        if prev is not None and self._online:
            self.poller.adopt_cursors(prev)
        self.poller.set_chat_enabled(self.ui_prefs.chat_translation)
        self.poller.chat_messages.connect(self._on_chat_messages)
        self.poller.radio_messages.connect(self._on_radio_messages)
        # 节流: map_changed 高频, 仅在线程外用 QTimer 切换”最新图像“避免每帧重建场景
        # 这里直接连接, QGraphicsScene 更新底图 pixmap 成本可接受
        self.poller.connection_changed.connect(self._on_connection)
        self.poller.state_changed.connect(self._on_state)
        self.poller.indicators_changed.connect(self._on_indicators)
        self.poller.map_changed.connect(self._on_map)
        self.poller.scene_changed.connect(self._on_scene)
        self.poller.map_info_changed.connect(self._on_map_info)
        self.poller.map_objects_frame.connect(self._on_map_objects)
        self.poller.hud_events_changed.connect(self._on_hud_events)
        self.poller.battle_state_changed.connect(self._on_battle_state)
        self.poller.mission_status_changed.connect(self._on_mission_status)
        self.poller.start()

    def reconnect_now(self) -> None:
        """刷新: 重开轮询线程, 重新探测端口并重建连接池。

        断开连接时点它等于"立刻重连", 不用等下一轮自动探活; 在线时点它是
        "重新拉一遍数据"。重连间隔小于对局去抖窗口, 在线刷新不会清空本局识别。
        """
        if self._retiring_poller is not None:
            if self._retiring_poller.isRunning():
                self.statusBar().showMessage(tr("正在等待旧轮询线程退出…"), 2000)
                return                              # 上一次刷新还没收尾
            # 上一次超时放弃后旧线程可能已经自己退出了: 允许直接重试,
            # 否则按钮会永远卡在"正在等待旧轮询线程退出"。
            self._retiring_poller = None
        self._reconnect_overdue = False
        self._retiring_poller = self.poller
        now = time.monotonic()
        self._reconnect_deadline = now + _RECONNECT_WAIT
        self._reconnect_busy_until = now + _RECONNECT_MIN_BUSY
        self.poller.stop()
        self.reconnect_button.set_busy(True)
        if self._online:
            self.statusBar().showMessage(tr("正在刷新战况数据…"), 2000)
        else:
            self.statusBar().showMessage(tr("正在重新连接战雷战术接口(localhost:8111)…"), 0)
        self._reconnect_timer.start()

    def _poll_reconnect(self) -> None:
        """等旧线程真正退出再建新线程: QThread 被销毁时还在跑会 fast-fail。"""
        old = self._retiring_poller
        if old is None:
            self._reconnect_timer.stop()
            return
        now = time.monotonic()
        # 线程退得很快, 但让转子至少转满 MIN_BUSY: 一闪而过的按钮等于没有反馈
        if now < self._reconnect_busy_until:
            return
        if old.isRunning():
            if now < self._reconnect_deadline:
                return
            # 超时也不能并发起第二个轮询线程: 旧线程还在跑, 两者会同时往 UI 发数据,
            # 而且新线程一接管, 旧线程的引用就丢了(closeEvent 再也等不到它)。
            # 先宽限一轮; 仍不退就报失败并**保留** _retiring_poller, 让关闭时还能收尾。
            if not self._reconnect_overdue:
                self._reconnect_overdue = True
                self._reconnect_deadline = now + _RECONNECT_WAIT
                self.statusBar().showMessage(tr("正在等待旧轮询线程退出…"), 2000)
                log.warning("旧轮询线程 %.1f 秒未退出, 再等一轮", _RECONNECT_WAIT)
                return
            self._reconnect_timer.stop()
            self.reconnect_button.set_busy(False)
            self.statusBar().showMessage(tr("重连失败，请重启程序"), 8000)
            log.error("旧轮询线程超过 %.1f 秒未退出, 放弃本次刷新", _RECONNECT_WAIT * 2)
            return
        self._reconnect_timer.stop()
        if not old.wait(0):
            # 理论到不了这里; 真到了同样不能并发, 直接报失败
            self.reconnect_button.set_busy(False)
            self.statusBar().showMessage(tr("重连失败，请重启程序"), 8000)
            return
        try:
            # 在线刷新: 接管旧线程游标, 本局历史不再重播一遍
            # 离线刷新: 不接, 让新线程重读最近的 HUD 历史, 当作断线期间的补数据
            self._create_poller(old if self._online else None)
        except Exception:
            log.exception("重开轮询线程失败")
            self._retiring_poller = None
            self.reconnect_button.set_busy(False)
            self.statusBar().showMessage(tr("重连失败，请重启程序"), 5000)
            return
        # 旧线程已经退出并让位给新线程: 清掉标记, 否则下一次点"刷新"会被
        # reconnect_now 开头的 `_retiring_poller is not None` 直接挡回来 —— 按钮只能用一次。
        self._retiring_poller = None
        self._reconnect_overdue = False
        self.reconnect_button.set_busy(False)
        self._refresh_context()
        if self._online:
            self.statusBar().showMessage(tr("战况数据已刷新"), 2000)
        else:
            # 端口仍不通: 别把"正在重连…"留在状态栏, 免得起新线程后看着像卡住
            self.statusBar().showMessage(
                tr("未连接到战雷战术接口(localhost:8111)。请在游戏设置中开启 Live 战术接口。"), 0)

    def _on_connection(self, online: bool) -> None:
        was_online = bool(getattr(self, "_online", False))
        self._online = bool(online)
        self.map_view.set_online(self._online)
        if self.battle.connection(online):
            # 重连=客户端可能重启, time/id 空间都会重来 => 按边界处理(需持续离线超过去抖窗口)
            self._awaiting_battle_map = True
            self._on_new_battle(self.battle.last_reason)
        if not self._online:
            self._reset_map_hint()
            self._live_maps.observe([], False, self._clock())
            self._ticket_battle_active = False
            self.map_view.set_ticket_eta(None)
            self._set_vehicle_kind("unknown")
            if self._scene is not None or self.ui_prefs.desktop_map_mode in ("follow", "adaptive"):
                self._render_game_objects([])
            self.statusBar().showMessage(
                tr("未连接到战雷战术接口(localhost:8111)。请在游戏设置中开启 Live 战术接口。"), 0)
        elif not was_online:
            # 重连成功: 覆盖掉离线提示与"正在重连…"的常驻消息
            self.statusBar().showMessage(tr("已连接战雷战术接口(localhost:8111)"), 3000)
        self.reconnect_button.set_hot(not self._online and not self._map_locked)

    def _on_scene(self, scene):
        scene = mapimg.resolve_scene(self.data_root, scene)
        if scene != self._game_scene:
            self._game_task = self._task_candidate = None
            self.map_view.set_ticket_eta(None)
            self._sync_zone_respawn_seconds()
        self._game_scene = scene
        # 两张不同几何的图可以属于同一局，场景切换不会清空识别池。
        self.battle.scene_changed(scene)
        if self._map_info is None and self.ui_prefs.desktop_map_mode in ("follow", "adaptive"):
            self._set_vehicle_kind("unknown")
            self._show_game_scene(scene, self._game_task)

    def _show_game_scene(self, scene, task=None, *, force=False):
        if self._map_locked or (scene == self._scene and not force):
            return
        if self._keep_active_plan():
            return
        self._scene = scene
        self._display_image_scene = None
        self._cache_display_scene = None
        self._set_heatmap_target()
        self.map_view.set_scene_name(scene)
        self.map_view.clear_map_grid()
        # 换图: 清空轨迹与事件标记(视为全新对局/重连)
        self.map_view.on_reconnect()
        self._nearby.reset()
        # 换图后清除旧视角锁定，等新地图对象到达后按当前模式定位。
        self.map_view.reset_fit_lock()
        # 换图后若是**部署/阵亡界面**(/map_obj 返回 0 字节), 也要先把这张图缓存的
        # 占领区与出生点画出来，使缺少实时数据时仍有地图要素。
        if scene is not None:
            self._render_game_objects([])
        self._sync_zone_respawn_seconds()
        # 加载该场景方案库
        self._schemes = markers_store.load_schemes(self.data_root, scene) if scene else []
        self._restore_scene_selection(scene)
        self._set_task_scope(task)

    # ---------------- 地图库：离线选图与规划 ----------------
    @mapimg.synchronized
    def maintain_map_library(self) -> dict:
        self._startup_library_timer.stop()
        empty = {"merged": [], "removed": []}
        if self._library_future is not None:
            return {**empty, "pending": True}
        snapshot = mapimg.library_snapshot(self.data_root)
        if snapshot == self._library_clean:
            return empty
        # 很小的缓存可立即完成。正常底图的解码和全库比对由单个后台任务负责。
        if len(snapshot) <= 4 and sum(size for _, size, _ in snapshot) <= 65536:
            try:
                report = self._apply_library_scan(snapshot, mapimg.matching_pairs(snapshot))
                if report is not None:
                    return report
            except OSError:
                pass  # 文件在读取中改动或暂时不可读，交给后台检查并报告。
        self._library_scan_snapshot = snapshot
        self._library_future = self._library_executor.submit(mapimg.matching_pairs, snapshot, self._library_cancel)
        self._library_timer.start()
        return {**empty, "pending": True}

    def _finish_library_scan(self):
        future = self._library_future
        if future is None or not future.done():
            return
        self._library_timer.stop()
        self._library_future = None
        snapshot = self._library_scan_snapshot
        try:
            neighbors = future.result()
            report = self._apply_library_scan(snapshot, neighbors)
        except OSError:
            if snapshot == mapimg.library_snapshot(self.data_root):
                log.exception(tr("读取地图库失败，已保留来源，下次刷新重试"))
                self._library_notify = False
                self.statusBar().showMessage(tr("部分底图读取失败，可刷新地图库重试"), 5000)
                return
            report = None
        if report is None:
            report = self.maintain_map_library()
            if report.get("pending"):
                return
        if report["merged"] or report["removed"]:
            if "library" in self.sidebar_pages:
                self.sidebar_pages["library"].editor._reload(report)
        if self._library_notify:
            self._library_notify = False
            merged = sum(len(names) for _, names in report["merged"])
            self.statusBar().showMessage(tr('地图库整理完成 · 合并 {0} 张 · 清理 {1} 张', merged, len(report['removed'])), 5000)

    def _apply_library_scan(self, snapshot, neighbors):
        report = mapimg.apply_library_scan(self.data_root, snapshot, neighbors)
        if report is None:
            return None
        if not neighbors and all(size for _, size, _ in snapshot):
            self._library_clean = snapshot
        else:
            self._library_clean = None
        mapping = {source: keep for keep, sources in report["merged"] for source in sources}
        if not mapping:
            return report
        self._rebind_map_scenes(mapping)
        return report

    def _rebind_map_scenes(self, mapping: dict[str, str]) -> None:
        self._rebind_selection_scenes(mapping)
        if self._game_scene in mapping or self._game_scene in mapping.values():
            self._task_catalog_scene = None
        self._game_scene = mapping.get(self._game_scene, self._game_scene)
        self._game_objects_scene = mapping.get(self._game_objects_scene, self._game_objects_scene)
        self._display_image_scene = mapping.get(self._display_image_scene, self._display_image_scene)
        self._live_maps.rebind(mapping)
        if self._game_image is not None:
            image, scene = self._game_image
            self._game_image = (image, mapping.get(scene, scene))
        for scene in {*mapping, *mapping.values()}:
            self._statics_fp.pop(scene, None)
        self._cache_display_scene = None
        if self._scene in mapping or self._scene in mapping.values():
            previous_id = self._current.id if self._current else None
            self._scene = mapping.get(self._scene, self._scene)
            self.map_view.set_scene_name(self._scene)
            self._schemes = markers_store.load_schemes(self.data_root, self._scene)
            self._restore_scene_selection(self._scene)
            saved = self._saved_current_scheme(self._visible_schemes())
            if saved is _UNSET:
                saved = next((scheme for scheme in self._visible_schemes() if scheme.id == previous_id),
                             self._default_scheme())
            self._current = saved
            self.map_view.set_scheme(self._current)
            self._refresh_scheme_list()

    def open_map_library(self) -> None:
        """在右侧栏进入地图库编辑状态，不再弹独立窗口。"""
        self._map_locked = True
        self.map_view.clear_map_grid()
        self._set_planning_view(True)
        self.sidebar_pages["library"].editor.select_displayed_task()
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr("地图库"), 3000)

    def _keep_active_plan(self) -> bool:
        if self._map_locked or not self.map_view.has_active_plan_edit():
            return False
        self.open_map_library()
        self.map_view.on_reconnect()
        return True

    def choose_map(self, scene: str, layout_index: int = 0, *, difficulty=None, zone_variant=0) -> None:
        """手动选一张图来规划: 用缓存底图(没有就给网格画布), 载入它的方案, 并**锁住**不跟随游戏。"""
        from PySide6.QtGui import QImage
        from ..agent import mapimg
        from .map_library import offline_canvas

        self._map_locked = True
        self._scene = scene
        self.map_view.set_air_map_active(False)
        self.map_view.set_scene_name(scene)
        self.map_view.on_reconnect()               # 清掉上一张图的轨迹/事件标记
        self.map_view.reset_fit_lock()

        base = mapimg.map_cache_path(self.data_root, scene)
        img = QImage(str(base)) if base.is_file() else QImage()
        note = ""
        if img.isNull():
            img = offline_canvas(scene)            # 没底图也能先摆标点
            note = tr(" · 无底图")
        self.map_view.load_image(img)
        self.map_view.fit_whole_map()              # 离线编辑应从整图开始，不继承上一张任务的缩放

        self._schemes = markers_store.load_schemes(self.data_root, scene)
        self._restore_scene_selection(scene)
        self.map_view.clear_objects()      # 离线规划图不显示游戏实时对象(与"空帧"区分, 见 clear_objects)
        self._set_planning_view(True)
        self._set_heatmap_target(scene if not note else None, offline=True)
        self.statusBar().showMessage(
            tr('离线规划：{0}{1}', map_name(scene), note), 3000)
        self.show_public_layout(layout_index, difficulty=difficulty, zone_variant=zone_variant)
        self.sidebar_pages["library"].editor.select_displayed_task()

    def show_public_layout(self, index: int, *, difficulty=None, spawn_only=False, zone_variant=0) -> None:
        """公开简报布局仅用于离线规划，阵营按任务中的两方显示。"""
        if not self._map_locked:
            return
        meta = mapimg.read_meta(self.data_root, self._scene)
        layouts = air_missions.briefings(meta)
        mode = difficulty if difficulty in SPAWN_MODES else "realistic"
        layout = layouts[index] if 0 <= index < len(layouts) else None
        areas = layout_areas(meta.get("public_image"), layout, mode) if layout else ()
        self.map_view.set_spawn_areas(areas, layout.get("crop_bounds") if layout else None)
        if spawn_only:
            return
        self.map_view.set_task_crop(None)
        if layout is None:
            self.map_view.clear_objects()
            self._set_task_scope(None)
            return
        self.map_view.set_task_crop(layout.get("crop_bounds"))
        self._set_task_scope(task_layout.prepare(layouts)[index])
        self.map_view.clear_objects()
        objects = air_missions.preview_objects(layout, zone_variant)
        self.map_view.set_arcade_preview(air_missions.arcade_view(layout, objects))
        if objects:
            self.map_view.set_map_objects(objects, record_tracks=False, public_layout=True)
        self.statusBar().showMessage(tr('离线规划：{0} · {1} · 蓝/红为任务双方',
                                        map_name(self._scene), mission_name(layout["name"])), 10000)

    def follow_game_map(self) -> None:
        """恢复最近收到的游戏地图，不必等待游戏下一次换图。"""
        self._end_edit_if_active()
        self._map_locked = False
        self._set_planning_view(False)
        self._desktop_live_map = None
        if self._live_maps.current is not None or self.ui_prefs.desktop_map_mode not in ("follow", "adaptive"):
            if self._live_maps.select(self.ui_prefs.desktop_map_mode, self._veh_kind) is not None:
                self._scene = None  # 即使仍是同图，也重新载入战局方案和任务
            self._refresh_live_map_choice()
            return
        if self._game_scene is not None:
            self._scene = None  # 同图编辑过后也重新载入游戏方案，结束连续编辑模式
            self._on_scene(self._game_scene)
        else:
            self._set_task_scope(None)
        if self._game_image is not None:
            image, scene = self._game_image
            if scene == self._game_scene:
                self._on_map(image, scene)
        if self._game_objects_scene == self._game_scene:
            fresh = self._clock() - self._game_objects_at <= LIVE_FRAME_SEC
            objs = self._game_objects if fresh else []
            self._update_vehicle_kind(objs)
            self._render_game_objects(objs)
        self.statusBar().showMessage(tr("已切回跟随游戏地图") if self._game_image else
                                     tr("已切回跟随游戏，等待游戏地图数据"), 5000)

    def _set_planning_view(self, on: bool) -> None:
        """编辑地图库时用完整侧栏，顶部导航一直保留。"""
        self._library_mode = bool(on)
        self._refresh_ticket_eta()
        self.map_view.refresh_annotation_proximity()
        if on:
            self.map_view.set_map_data_hint("")
            self.map_view.clear_fire_control_guides()
        self._apply_overlay_items()
        page = "library" if on else "live"
        if self._sidebar_page != page:
            self._show_sidebar(page)
        if not on and self._heatmap_target[3]:
            self._set_heatmap_target()
        else:
            self._refresh_heatmap()
        self._sync_right_visibility()

    @mapimg.synchronized
    def rename_map(self, old: str, new: str) -> bool:
        old, new = (old or "").strip(), (new or "").strip()
        if not old or not new or mapimg.scene_path(self.data_root, old) == mapimg.scene_path(self.data_root, new):
            return False
        try:
            mapimg.rename_map_data(self.data_root, old, new)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("重命名地图"), tr('改名失败：{0}', exc))
            return False
        self._rebind_map_scenes({old: new})
        if "library" in self.sidebar_pages:
            self.sidebar_pages["library"].refresh()
        self.statusBar().showMessage(tr('地图已重命名：{0} → {1}', old, new), 5000)
        return True

    def _on_new_battle(self, reason: str = "") -> None:
        """统一重置本局状态，并记录清空原因。"""
        self._had_live_objects = False
        self._reset_map_hint()
        self._radio_alerts.clear()
        if self.battle.hud_closed:
            self._awaiting_battle_map = True
            self._keep_active_plan()
        self._set_vehicle_kind("unknown")
        if not self._awaiting_battle_map:
            self._reset_game_task()
        self._tickets.reset()
        self._ticket_scene = None
        self.map_view.set_ticket_eta(None)
        self.map_view.set_zone_respawn_seconds(DEFAULT_RESPAWN_SECONDS)
        self.map_view.reset_fit_lock(new_battle=True)
        self._live_maps = LiveMaps()
        self._desktop_live_map = None
        self._game_objects = []
        self._game_objects_map = None
        self._game_objects_scene = None
        self._game_objects_at = -1e9
        self._last_live_at = -1e9
        self._cache_display_scene = None
        if not self._map_locked:
            self.map_view.clear_map_grid()
            self.map_view.on_reconnect()           # 轨迹、死亡环及旧单位不能跨局
            if self.ui_prefs.desktop_map_mode not in ("follow", "adaptive"):
                self._show_preferred_map()
        why = reason or self.battle.last_reason or tr("未记录原因")
        line = f"#{self.battle.battle_id} {why}"
        self.clear_log.append(line)
        if len(self.clear_log) > 50:
            del self.clear_log[:-50]
        self.event_panel.clear_feed()
        self._feed_seen.clear()
        self.alerts.reset()
        self._fresh_roster()
        message = (tr("本局已清空 · {0}", why) if self.battle.hud_closed
                   else tr('新一局开始（第 {0} 局）· {1}', self.battle.battle_id, why))
        self.statusBar().showMessage(message, 8000)
        log.info("清空识别池: %s", line)        # 原因留痕统一进 logs/wtmonitor.log

    def _maybe_show_unconnected(self):
        # 简单提示: 若 1.5s 后仍离线, 给状态栏提示
        QTimer.singleShot(1500, self._check_online)

    def _check_online(self):
        if not getattr(self, "_online", False):
            self.statusBar().showMessage(tr("未连接到战雷战术接口(localhost:8111)。请在游戏设置中开启 Live 战术接口。"), 0)

    # ---------------- Scheme ops ----------------
    def _live_task_catalog(self):
        if self._task_catalog_scene != self._game_scene:
            meta = mapimg.read_meta(self.data_root, self._game_scene)
            self._task_catalog = task_layout.prepare(air_missions.briefings(meta), meta.get("public_image"))
            self._task_catalog_scene = self._game_scene
        return self._task_catalog

    def _reset_game_task(self):
        self._game_task = self._task_candidate = None
        self._apply_live_task()

    def _apply_live_task(self) -> None:
        if self._live_maps.current is not None:
            self._live_maps.current.task = self._game_task
            if self._scene != self._game_scene:
                return
        if not self._map_locked and self._task is not self._game_task and not self._keep_active_plan():
            self._set_task_scope(self._game_task)
        self._sync_zone_respawn_seconds()

    def _choose_live_task(self):
        context = (self._game_scene, self.battle.battle_id)
        tasks = {task.id: task for task in self._live_task_catalog() if task is not None}
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("本局任务"))
        dialog.resize(460, 140)
        body = QVBoxLayout(dialog)
        mode_combo = task_mode_combo()
        body.addWidget(mode_combo)
        choices = QComboBox()
        choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        body.addWidget(choices)

        def filter_choices():
            previous = choices.currentData()
            mode = mode_combo.currentData()
            choices.clear()
            choices.addItem(tr("自动识别"), None)
            for task in tasks.values():
                if mode == "all" or mode in task.modes:
                    label = f"{task_choice_name(task)}（{task.id}）"
                    choices.addItem(label, task.id)
                    choices.setItemData(choices.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
            choices.setCurrentIndex(max(0, choices.findData(previous)))

        filter_choices()
        if self._game_task is not None:
            choices.setCurrentIndex(max(0, choices.findData(self._game_task.id)))
        mode_combo.currentIndexChanged.connect(filter_choices)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("确定"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        ok = dialog.exec() == QDialog.DialogCode.Accepted
        choice = choices.currentData()
        mode = mode_combo.currentData()
        dialog.deleteLater()
        if ok and not self._map_locked and context == (self._game_scene, self.battle.battle_id):
            self._game_task = tasks.get(choice)
            if self._game_task and mode in SPAWN_MODES:
                self._game_task = replace(self._game_task, spawn_areas=self._game_task.spawn_by_mode.get(mode, ()))
            self._task_candidate = None
            self._apply_live_task()

    def _visible_schemes(self):
        ids = self._task.ids if self._task else set()
        return [scheme for scheme in self._schemes if not scheme.task_ids or not ids.isdisjoint(scheme.task_ids)]

    def _default_scheme(self):
        schemes = self._visible_schemes()
        if self._task:
            match = next((scheme for scheme in schemes if scheme.task_ids), None)
            if match is not None:
                return match
        return schemes[0] if schemes else None

    def _selection_record(self, scene):
        if not scene:
            return None
        record = self._scheme_selections.get(scene)
        return record if isinstance(record, dict) else None

    def _save_scheme_selections(self):
        try:
            scheme_selection.save(self.data_root, self._scheme_selections)
        except Exception:
            log.warning("保存方案选择失败，保留当前内存选择", exc_info=True)

    def _restore_scene_selection(self, scene):
        """载入该地图已保存的叠加方案，始终只保留当前地图仍存在的方案。"""
        existing = {scheme.id for scheme in self._schemes}
        record = self._selection_record(scene)
        references = record.get("references", []) if record else []
        self._shown_schemes = {scheme_id for scheme_id in references if scheme_id in existing}

    def _saved_current_scheme(self, visible):
        """按任务ID优先、通用选择其次恢复手选当前方案；无记录返回 _UNSET。"""
        record = self._selection_record(self._scene)
        if record is None:
            return _UNSET
        by_id = {scheme.id: scheme for scheme in visible}
        if self._task is not None:
            task_keys = [self._task.id] if self._task.id else []
            for task_id in sorted(getattr(self._task, "ids", ()) or ()):
                if task_id not in task_keys:
                    task_keys.append(task_id)
            tasks = record.get("tasks") or {}
            for task_id in task_keys:
                if task_id not in tasks:
                    continue
                scheme_id = tasks[task_id]
                if scheme_id is None:
                    return None
                if scheme_id in by_id:
                    return by_id[scheme_id]
        if "common" in record:
            scheme_id = record["common"]
            if scheme_id is None:
                return None
            if scheme_id in by_id:
                return by_id[scheme_id]
        return _UNSET

    def _remember_manual_current(self, scene, scheme):
        """只记录用户明确的手选，不把自动默认写进选择记录。"""
        if not scene:
            return
        record = self._scheme_selections.setdefault(scene, {"tasks": {}, "references": []})
        record.setdefault("tasks", {})
        record.setdefault("references", [])
        task_ids = set()
        if self._task is not None and scene == self._scene:
            task_ids.update(getattr(self._task, "ids", ()) or ())
            if self._task.id:
                task_ids.add(self._task.id)
        if scheme is None:
            if task_ids:
                for task_id in task_ids:
                    record["tasks"][task_id] = None
            else:
                record["common"] = None
        else:
            scheme_task_ids = [task_id for task_id in (scheme.task_ids or ())
                               if isinstance(task_id, str) and task_id]
            if scheme_task_ids:
                for task_id in scheme_task_ids:
                    record["tasks"][task_id] = scheme.id
                for task_id in task_ids:
                    record["tasks"][task_id] = scheme.id
            else:
                record["common"] = scheme.id
                for task_id in task_ids:
                    record["tasks"][task_id] = scheme.id
        self._save_scheme_selections()

    def _remember_references(self):
        if not self._scene:
            return
        existing = {scheme.id for scheme in self._schemes}
        record = self._scheme_selections.setdefault(self._scene, {"tasks": {}, "references": []})
        record.setdefault("tasks", {})
        record["references"] = sorted(scheme_id for scheme_id in self._shown_schemes
                                      if scheme_id in existing)
        self._save_scheme_selections()

    def _forget_scheme_selection(self, scene, scheme_id):
        if not scene:
            return
        record = self._scheme_selections.get(scene)
        if not isinstance(record, dict):
            return
        changed = False
        if record.get("common") == scheme_id:
            record.pop("common", None)
            changed = True
        tasks = record.get("tasks")
        if isinstance(tasks, dict):
            for task_id in [key for key, value in tasks.items() if value == scheme_id]:
                tasks.pop(task_id, None)
                changed = True
        references = record.get("references")
        if isinstance(references, list):
            kept = [item for item in references if item != scheme_id]
            if kept != references:
                record["references"] = kept
                changed = True
        if not record.get("tasks") and not record.get("references") and "common" not in record:
            self._scheme_selections.pop(scene, None)
            changed = True
        if changed:
            self._save_scheme_selections()

    def _rebind_selection_scenes(self, mapping):
        changed = False
        for source, destination in (mapping or {}).items():
            if (not isinstance(source, str) or not isinstance(destination, str)
                    or not source or not destination or source == destination):
                continue
            record = self._scheme_selections.pop(source, None)
            if not isinstance(record, dict):
                continue
            changed = True
            existing = self._scheme_selections.get(destination)
            if not isinstance(existing, dict):
                self._scheme_selections[destination] = record
                continue
            if "common" not in existing and "common" in record:
                existing["common"] = record["common"]
            tasks = existing.setdefault("tasks", {})
            for task_id, scheme_id in (record.get("tasks") or {}).items():
                tasks.setdefault(task_id, scheme_id)
            references = existing.setdefault("references", [])
            for scheme_id in record.get("references") or []:
                if scheme_id not in references:
                    references.append(scheme_id)
        if changed:
            self._save_scheme_selections()

    def _set_task_scope(self, task):
        self._task = task
        if not self._map_locked:
            self.map_view.set_spawn_areas(task.spawn_areas if task else (), task.spawn_bounds if task else None)
        visible = self._visible_schemes()
        saved = self._saved_current_scheme(visible)
        self._current = self._default_scheme() if saved is _UNSET else saved
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()

    def _bind_current_task(self):
        scheme = self._current
        scene = self._scene
        if scheme is None or scene is None:
            return
        layouts = mapimg.mission_layouts(self.data_root, scene)
        tasks = {task.id: task for task in task_layout.prepare(layouts) if task is not None}
        if not tasks:
            return
        old = set(scheme.task_ids)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("绑定任务"))
        dialog.resize(460, 440)
        body = QVBoxLayout(dialog)
        hint = QLabel(tr("勾选要共用此方案的任务。全部取消勾选则设为地图通用方案。"))
        hint.setWordWrap(True)
        body.addWidget(hint)
        mode_combo = task_mode_combo()
        body.addWidget(mode_combo)
        task_list = QListWidget()
        task_list.setWordWrap(True)
        body.addWidget(task_list)
        known = set().union(*(task.ids for task in tasks.values()))
        current_id = self._task.id if self._task else None
        rows = []
        for task in tasks.values():
            bound_ids = old.intersection(task.ids)
            checked = bool(bound_ids) if old else task.id == current_id
            rows.append((task_choice_name(task), bound_ids or {task.id}, checked, task.modes))
        rows.extend((tr('已不可用的任务（{0}）', key), {key}, True, {"other"}) for key in sorted(old - known))
        mode_role = Qt.ItemDataRole.UserRole + 1
        for name, ids, checked, modes in rows:
            item = QListWidgetItem(name, task_list)
            item.setData(Qt.ItemDataRole.UserRole, sorted(ids))
            item.setData(mode_role, sorted(modes))
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

        def filter_tasks():
            mode = mode_combo.currentData()
            for index in range(task_list.count()):
                item = task_list.item(index)
                item.setHidden(mode != "all" and mode not in item.data(mode_role))

        mode_combo.currentIndexChanged.connect(filter_tasks)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("保存绑定"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted or self._scene != scene or not any(item is scheme for item in self._schemes):
            return
        selected = set()
        for index in range(task_list.count()):
            item = task_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                selected.update(item.data(Qt.ItemDataRole.UserRole))
        if selected == old:
            return
        previous = scheme.task_ids
        scheme.task_ids = sorted(selected)
        if not self.persist_schemes():
            scheme.task_ids = previous
            self._refresh_scheme_list()
        elif self._current is scheme and scheme not in self._visible_schemes():
            self._set_task_scope(self._task)

    def _refresh_scheme_list(self):
        """重建方案列表并高亮当前方案(不触发切换)。"""
        self._known_scheme_ids = {scheme.id for scheme in self._schemes}
        visible = self._visible_schemes()
        self.scheme_list.blockSignals(True)
        self.scheme_list.clear()
        for s in visible:
            name = s.name + (tr(" · 已绑定任务") if s.task_ids else "")
            it = QListWidgetItem(name)
            it.setData(Qt.ItemDataRole.UserRole, s.id)
            self.scheme_list.addItem(it)
            active = s is self._current
            holder = QWidget()
            holder.setObjectName("schemeRow")
            holder.setProperty("active", active)
            holder.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            holder.setAutoFillBackground(True)
            holder.setToolTip(name)
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(6, 4, 6, 4)
            label = ElidedLabel(name)
            label.setObjectName("schemeRowName")
            label.setProperty("active", active)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label, 1)
            check = QCheckBox()
            check.setToolTip(tr("叠加显示此方案"))
            check.setAccessibleName(tr("叠加显示此方案") + " " + s.name)
            check.setChecked(active or s.id in self._shown_schemes)
            check.setEnabled(not active)
            check.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            check.toggled.connect(lambda checked, sid=s.id: self._toggle_reference(sid, checked))
            layout.addWidget(check)
            # 方案名由 ElidedLabel 省略，长文本不应撑宽整行。
            it.setSizeHint(QSize(0, holder.sizeHint().height() + 2))
            self.scheme_list.setItemWidget(it, holder)
        if self._current:
            idx = next((i for i, s in enumerate(visible) if s.id == self._current.id), -1)
            if idx >= 0:
                self.scheme_list.setCurrentRow(idx)
        self.scheme_list.blockSignals(False)
        self._refresh_references()
        if visible:
            row_count = min(len(visible), _MAX_VISIBLE_SCHEME_ROWS)
            rows_height = sum(self.scheme_list.sizeHintForRow(row) for row in range(row_count))
            self.scheme_list.setFixedHeight(rows_height + 2 * self.scheme_list.frameWidth())
        self.scheme_list.setVisible(bool(visible))
        self.scheme_empty.setVisible(not visible)
        self.scheme_empty.setText(tr("暂无方案") if self._scene else tr("等待地图"))
        self.scheme_actions["new"].setEnabled(self._scene is not None)
        for key in ("rename", "delete"):
            self.scheme_actions[key].setEnabled(self._current is not None)
        bind = self.scheme_actions["bind"]
        for action in self._copy_actions:
            action.setEnabled(bool(self._current and (self._current.markers or self._current.areas)))
        catalog = self._live_task_catalog() if not self._map_locked and self._game_scene else []
        bind.setEnabled(self._current is not None and (self._task is not None or any(catalog)))
        self.scheme_task.setVisible(self._task is not None or bool(catalog))
        self.scheme_task.setEnabled(not self._map_locked and bool(catalog))
        self.scheme_task.setText(mission_name(self._task.name) if self._task else tr("任务未确认 · 手动选择…"))
        task_hint = mission_name(self._task.name) if self._task else tr("任务未确认")
        if catalog:
            task_hint += tr("\n点击可手动选择本局任务")
        self.scheme_task.setToolTip(task_hint)
        shown, total = len(visible), len(self._schemes)
        if shown < total:
            detail = tr("部分方案绑定到其他任务。切换任务可查看。")
            self._set_panel_count("schemes", tr('显示 {0}/{1} 套', shown, total), f"{shown}/{total}", detail)
        else:
            detail = ""
            self._set_panel_count("schemes", tr('{0} 套', shown), str(shown))
        self.scheme_visibility_hint.setText(detail)
        self.scheme_visibility_hint.setVisible(bool(detail))
        self._refresh_marker_list()
        self._refresh_context()

    def _on_scheme_clicked(self, item: QListWidgetItem, _previous=None):
        """点击列表项时切换方案。"""
        if item is None:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        s = next((x for x in self._visible_schemes() if x.id == sid), None)
        if s is None or (self._current is not None and s.id == self._current.id):
            return
        self._current = s
        self.map_view.set_scheme(s)
        self._remember_manual_current(self._scene, s)
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr('已切换到方案「{0}」', s.name), 3000)

    def _refresh_marker_list(self):
        with QSignalBlocker(self.marker_list):
            self.marker_list.clear()
            if self._current:
                for marker in self._current.markers:
                    name = tr(MARKER_TYPES.get(marker.type, MARKER_TYPES["custom"])[0])
                    self._add_scheme_entry(f"[{name}] {marker.label or tr('(无标签)')}", "marker", marker.id)
                for number, area in enumerate(self._current.areas, 1):
                    self._add_scheme_entry(f"[{tr(AREA_TYPES[area.type])}] {number}", "area", area.id)
        has_entries = self.marker_list.count() > 0
        self.marker_section.setVisible(self._current is not None)
        self.marker_list.setVisible(has_entries)
        self.marker_empty.setVisible(not has_entries)
        if not self._current:
            return
        self._on_map_selection_changed()
        scheme = self._current
        if self.map_view._sniper_sites:
            self.statusBar().showMessage(tr('扇形表示历史主要射向。悬停展开，单击固定，点空白恢复。'))
            return
        self.statusBar().showMessage(tr('场景: {0} | 方案: {1} | 标点 {2} | 连线 {3} | 区域 {4}', self._scene or '?', scheme.name, len(scheme.markers), len(scheme.paths), len(scheme.areas)), 0)

    def _add_scheme_entry(self, label, kind, entry_id):
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, entry_id)
        item.setData(Qt.ItemDataRole.UserRole + 1, kind)
        self.marker_list.addItem(item)

    def _scheme_entry_item(self, entry):
        if entry is None:
            return None
        items = (self.map_view._area_items if entry.data(Qt.ItemDataRole.UserRole + 1) == "area"
                 else self.map_view._marker_items)
        return items.get(entry.data(Qt.ItemDataRole.UserRole))

    def _area_list_menu(self, pos):
        entry = self.marker_list.itemAt(pos)
        item = self._scheme_entry_item(entry)
        sniper = isinstance(item, MarkerItem) and item.marker.type == 'sniper'
        if (sniper or isinstance(item, AreaItem)) and not self.map_view._area_editor:
            self.marker_list.setCurrentItem(entry)
            menu = AimMenu(self.marker_list)
            if sniper:
                self.map_view.add_sector_actions(menu, item.marker)
            else:
                self.map_view.add_area_actions(menu, item.area)
            menu.exec(self.marker_list.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def _on_marker_selected(self):
        with QSignalBlocker(self.map_view._scene):
            self.map_view._scene.clearSelection()
            for entry in self.marker_list.selectedItems():
                graphic = self._scheme_entry_item(entry)
                if graphic is not None:
                    graphic.setSelected(True)
        self.map_view.refresh_sniper_focus()

    def _on_map_selection_changed(self):
        selected = set(self.map_view._scene.selectedItems())
        with QSignalBlocker(self.marker_list):
            first = -1
            for row in range(self.marker_list.count()):
                entry = self.marker_list.item(row)
                match = self._scheme_entry_item(entry) in selected
                entry.setSelected(match)
                if match and first < 0:
                    first = row
            self.marker_list.setCurrentRow(first, QItemSelectionModel.SelectionFlag.NoUpdate)

    def _toggle_reference(self, sid, checked):
        if sid not in {scheme.id for scheme in self._visible_schemes()}:
            return
        if checked:
            self._shown_schemes.add(sid)
        else:
            self._shown_schemes.discard(sid)
        self._refresh_references()
        self._remember_references()

    def _refresh_references(self):
        self.map_view.set_references([s for s in self._visible_schemes()
                                      if s is not self._current and s.id in self._shown_schemes])

    def _scheme_menu(self, pos):
        item = self.scheme_list.itemAt(pos)
        if item is None:
            return
        source = next(s for s in self._schemes if s.id == item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self.scheme_list)
        targets = menu.addMenu(tr("合并到方案"))
        for scheme in self._schemes:
            if scheme is not source:
                targets.addAction(scheme.name, lambda checked=False, dest=scheme: self.map_view.apply_group(dest, source))
        targets.setEnabled(bool(targets.actions()) and bool(source.markers or source.areas))
        menu.exec(self.scheme_list.viewport().mapToGlobal(pos))
        menu.deleteLater()

    @mapimg.synchronized
    def _undo_edit(self):
        editor = self.map_view._area_editor
        if editor is not None:
            editor.undo()
            return
        index = next((i for i in reversed(range(len(self._undo_history)))
                      if self._undo_history[i][0] == self._scene), None)
        if index is None:
            return
        scene, before, after = self._undo_history[index]
        try:
            path = markers_store.scheme_file(self.data_root, scene)
            stored = markers_store.read_schemes(path) if path.exists() else []
            records = {s.id: s.to_dict() for s in stored}
            local = {s.id: s.to_dict() for s in self._schemes}
            if any(records.get(k) != value or local.get(k) != value for k, value in after.items()):
                self.statusBar().showMessage(tr("方案已变更，无法撤回这次编辑"), 4000)
                return
            for key, value in before.items():
                if value is None:
                    records.pop(key, None)
                else:
                    records[key] = value
            restored = [Scheme.from_dict(r) for r in records.values()]
            markers_store.save_schemes(self.data_root, scene, restored)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("方案未保存"), str(exc))
            return
        del self._undo_history[index]
        current_id = self._current.id if self._current else None
        self._schemes = restored
        self._current = next((s for s in self._visible_schemes() if s.id == current_id), self._default_scheme())
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr("已撤回上一次编辑"), 3000)

    def _on_marker_dbl(self, it):
        gi = self._scheme_entry_item(it)
        if gi is not None and not self.map_view._area_editor:
            self.map_view.user_adjusted_view()
            self.map_view.centerOn(gi)

    def _new_scheme(self):
        if self._scene is None:
            self.statusBar().showMessage(tr("请先进入游戏地图或在地图库选择地图，再新建方案"), 5000)
            return
        context = (self._scene, self._task)
        name, ok = QInputDialog.getText(self, tr("新建方案"), tr("方案名:"))
        if not ok or context != (self._scene, self._task):
            return
        self.create_scheme_for(self._scene or "_unknown", name or tr("未命名方案"))

    def _rename_current(self):
        scheme = self._current
        if not scheme:
            QMessageBox.information(self, tr("提示"), tr("请先选择方案。")); return
        name, ok = QInputDialog.getText(self, tr("重命名方案"), tr("方案名:"), text=scheme.name)
        if ok and name and self._current is scheme:
            scheme.name = name
            self.persist_schemes()
            self._refresh_scheme_list()

    def _delete_current(self):
        scheme = self._current
        if not scheme:
            return
        if (QMessageBox.question(self, tr("确认"), tr('删除方案 [{0}]?', scheme.name)) != QMessageBox.Yes
                or self._current is not scheme):
            return
        previous = list(self._schemes)
        deleted_id = self._current.id
        self._schemes = [s for s in self._schemes if s.id != deleted_id]
        if not self.persist_schemes():
            self._schemes = previous
            return
        self._shown_schemes.discard(deleted_id)
        self._forget_scheme_selection(self._scene, deleted_id)
        self._current = self._default_scheme()
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()

    # ---------------- Public helpers for children ----------------
    def _export_scheme(self, *, chinese=False):
        if self._current is None:
            return
        from ..store.share_code import EXTENDED_PREFIX, encode
        try:
            code = encode(self._current, chinese=chinese)
        except ValueError as exc:
            QMessageBox.warning(self, tr("无法生成分享码"), str(exc))
            return
        QApplication.clipboard().setText(code)
        hint = (tr("汉字短码已复制 · 请用支持 WT5 的终端导入") if chinese else
                tr("分享码已复制 · 请用支持 WT4 的终端导入") if code.startswith(EXTENDED_PREFIX) else
                tr("分享码已复制，可粘贴发送给他人"))
        self.statusBar().showMessage(hint, 5000)

    def _export_files(self):
        from .share_scheme import open_export
        open_export(self)

    def _import_batch(self, paths=None):
        from .share_scheme import open_batch
        open_batch(self, self, paths)

    def dragEnterEvent(self, event):
        from .share_scheme import plan_paths
        if plan_paths(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self, event):
        from .share_scheme import plan_paths
        paths = plan_paths(event)
        if paths:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            QTimer.singleShot(0, self, lambda: self._import_batch(paths))

    def _import_scheme(self):
        from .share_scheme import ImportSchemeDialog
        dialog = ImportSchemeDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.saved_scheme is not None:
            scheme = dialog.saved_scheme
            self.choose_map(scheme.scene)
            # choose_map reloads the stored objects; activate that same instance for editing.
            imported = next(item for item in self._schemes if item.id == scheme.id)
            self.choose_scheme_for(scheme.scene, imported)
            hint = tr(" · 请通过「绑定任务…」为出生区选择对应任务") if any(a.type == "rally" for a in scheme.areas) else ""
            self.statusBar().showMessage(tr('已导入新方案「{0}」{1}', scheme.name, hint), 8000)
        dialog.deleteLater()

    @mapimg.synchronized
    def save_imported_scheme(self, scheme):
        scene = mapimg.resolve_scene(self.data_root, scheme.scene)
        if not mapimg.map_cache_path(self.data_root, scene).is_file():
            raise ValueError(tr("所选地图已移除，请重新选择地图并预览"))
        if self._scene == scene and self.persist_schemes() is False:
            raise ValueError(tr("当前方案尚未成功保存"))
        path = markers_store.scheme_file(self.data_root, scene)
        schemes = markers_store.read_schemes(path) if path.exists() else []
        if any(item.id == scheme.id for item in schemes):
            raise ValueError(tr("这份预览已经保存，请重新预览后再导入"))
        scheme.scene = scene
        markers_store.save_schemes(self.data_root, scene, [*schemes, scheme])

    def persist_schemes(self):
        if self._scene is None:
            return False
        try:
            canonical, schemes = self._write_current_schemes()
        except (OSError, ValueError) as exc:
            log.warning("方案未保存，保留现有文件: %s", exc)
            QMessageBox.warning(self, tr("方案未保存"), tr('{0}\n当前编辑仍留在窗口中，请先恢复文件后再保存。', exc))
            return False
        self._schemes = schemes
        if canonical != self._scene:
            self._rebind_selection_scenes({self._scene: canonical})
            self._scene = canonical
            self.map_view.set_scene_name(canonical)
        self._refresh_scheme_list()
        return True

    @mapimg.synchronized
    def _write_current_schemes(self):
        canonical = mapimg.resolve_scene(self.data_root, self._scene)
        local = {scheme.id: scheme for scheme in self._schemes}
        # Keep schemes moved here by map maintenance while honoring local deletions.
        # 严格读取：读不出就抛给 persist_schemes 弹窗，不能当空库合并后覆盖。
        path = markers_store.scheme_file(self.data_root, canonical)
        stored = markers_store.read_schemes(path) if path.exists() else []
        combined = {scheme.id: scheme for scheme in stored
                    if scheme.id not in self._known_scheme_ids or scheme.id in local}
        combined.update(local)
        schemes = list(combined.values())
        previous_scenes = [scheme.scene for scheme in schemes]
        for scheme in schemes:
            scheme.scene = canonical
        try:
            markers_store.save_schemes(self.data_root, canonical, schemes)
        except (OSError, ValueError):
            for scheme, previous in zip(schemes, previous_scenes):
                scheme.scene = previous
            raise
        before = {s.id: s.to_dict() for s in stored}
        after = {s.id: s.to_dict() for s in schemes}
        changed = [k for k in dict.fromkeys([*before, *after]) if before.get(k) != after.get(k)]
        if changed:
            self._undo_history.append((canonical, {k: before.get(k) for k in changed},
                                       {k: after.get(k) for k in changed}))
        return canonical, schemes

    def new_scheme(self, name: str):
        self.create_scheme_for(self._scene or "_unknown", name)

    def create_scheme_for(self, scene: str | None, name: str):
        s = Scheme.fresh(scene or "_unknown", name)
        # 若 fly-by: 当前 _scene 已是该 scene 则同步加入并激活
        if scene == self._scene or (scene == "_unknown" and self._scene):
            if self._task:
                s.task_ids = [self._task.id]
            self._schemes.append(s)
            self._current = s
            self.map_view.set_scheme(s)
            self.persist_schemes()
            self._refresh_scheme_list()
        else:
            # 写入目标地图的方案库, 但不切换。严格读取：读不出就提示，不能当空库覆盖。
            try:
                path = markers_store.scheme_file(self.data_root, scene)
                others = markers_store.read_schemes(path) if path.exists() else []
                others.append(s)
                markers_store.save_schemes(self.data_root, scene, others)
            except (OSError, ValueError) as exc:
                log.warning("给地图 %s 新建方案失败，保留原文件: %s", scene, exc)
                QMessageBox.warning(self, tr("方案未保存"), str(exc))
                return
            QMessageBox.information(self, tr("提示"), tr('已为地图 [{0}] 新建方案 [{1}]。', scene, name))

    def choose_scheme_for(self, scene: str | None, scheme: Scheme | None):
        if (scheme is not None and scheme.task_ids
                and (scene != self._scene or not any(item.id == scheme.id
                                                   for item in self._visible_schemes()))):
            return
        # 来自 picker 的应用
        if scene != self._scene:
            # 切换到目标场景(罕见: 重命名后)
            self._scene = scene
            self.map_view.set_scene_name(scene)
            self._schemes = markers_store.load_schemes(self.data_root, scene)
            self._restore_scene_selection(scene)
        if scheme is not None and not any(item.id == scheme.id for item in self._visible_schemes()):
            return
        self._current = scheme
        self.map_view.set_scheme(scheme)
        self._remember_manual_current(scene, scheme)
        self._refresh_scheme_list()

    def rename_scene(self, old: str, new: str) -> bool:
        return self.rename_map(old, new)

    def _open_picker(self):
        from .scheme_picker import SchemePicker
        dlg = SchemePicker(self, self._scene or "_unknown", self._visible_schemes(), self)
        dlg.exec()

    # ---------------- shutdown ----------------
    def closeEvent(self, e):
        if self.update_button is not None and not self.update_button.can_close():
            e.ignore()
            QTimer.singleShot(400, self.close)
            return
        self.fire_hotkeys.stop()
        self._roster_width_timer.stop()
        self._save_tiers()
        self._startup_library_timer.stop()
        self._library_timer.stop()
        dialog = getattr(self, "_combat_position_dialog", None)
        if dialog is not None:
            dialog.close()
        self._library_cancel.set()
        self._library_executor.shutdown(wait=False, cancel_futures=True)
        self.phone_mirror.stop()
        self._roster_timer.stop()
        self._reconnect_timer.stop()
        self.poller.stop()
        if self._retiring_poller is not None:
            self._retiring_poller.stop()
        self._chat_translator.stop()
        if not self._chat_translator.wait(100):
            e.ignore()
            QTimer.singleShot(250, self.close)
            return
        self._ratings.stop()
        if not self._ratings.wait(100):
            e.ignore()
            QTimer.singleShot(250, self.close)
            return
        if not self.poller.wait(3000):
            e.ignore()                         # 请求尚在结束时不销毁仍工作的 QThread
            QTimer.singleShot(250, self.close)
            return
        if self._retiring_poller is not None and not self._retiring_poller.wait(3000):
            e.ignore()                         # 刷新留下的旧线程同样不能带进销毁
            QTimer.singleShot(250, self.close)
            return
        if self._combat_overlay is not None:
            self._combat_overlay.close()
        maximized = self.isMaximized()
        geometry = self.normalGeometry() if maximized or self.isMinimized() else self.geometry()
        if geometry.isValid():
            self.ui_prefs.window_geometry = geometry.getRect()
            self.ui_prefs.window_maximized = maximized
        self._save_ui_prefs()
        super().closeEvent(e)
