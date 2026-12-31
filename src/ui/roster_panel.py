"""载具识别面板：按阵营分组列出每个人用过的载具，并区分存活/重生中/离场。

阵营不是接口给的 —— 是拿我的昵称从「甲 (载具) 击落了 乙 (载具)」这类文案里做二分图染色推出来的，
所以顶部会提示未配置昵称的情况。存活状态同理只用可证实的时间序证据（见 src/agent/roster.py 顶部）。

被击毁的玩家标为「重生中」，当前载具显示未知，历史载具仍可展开查看。明确离场的玩家才隐藏。
未定阵营的玩家按状态分组，分隔行和玩家处于同一层级。
勾选框只隐藏**已离场**的人（重生中保持可见）；偏好由主窗口存进 ui_state.json。
"""
from __future__ import annotations

import time
from typing import Optional
from urllib.parse import quote

from PySide6.QtCore import Qt, Signal, QTimer, QUrl
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QPalette, QRegion
from PySide6.QtWidgets import (
    QApplication, QMenu,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QLineEdit, QHeaderView, QCheckBox, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
)

from ..i18n import tr
from ..agent.mapobj import TEAM_COLORS
from ..agent.player_rating import lookup_nick, rating_tooltip
from ..agent.roster import STATUS_LABELS, STATUS_ORDER, TEAM_LABELS
from ..agent.tier_history import team_weights
from . import theme
from .scrolling_text import FRAME_MS, draw_scrolling_text

_UNKNOWN = "unknown"
_SELF_NAME_COLOR = "#b8860b"
# 不在场上的人整体压暗, 让"还活着的"一眼能扫出来; 重生中比离场亮一档(他还会回来)
_DIM = {"killed": "#b0a08a", "left": "#7d6f96", "unknown": "#b0b0b5"}
_STATUS_ROLE = Qt.ItemDataRole.UserRole + 1
_SCROLL_ROLE = Qt.ItemDataRole.UserRole + 2
_NICK_ROLE = Qt.ItemDataRole.UserRole + 3
_KILLER_COLOR = "#ffbe55"
_KILLER_BACKGROUND = "#473321"


class RosterDelegate(QStyledItemDelegate):
    """保留 Qt 的选中背景和状态色，只重绘正在滚动的单元格。"""

    def __init__(self, tree):
        super().__init__(tree)
        self._viewport = tree.viewport()
        self._dirty = QRegion()
        self._timer = QTimer(self, singleShot=True, interval=FRAME_MS)
        self._timer.timeout.connect(self._repaint_scrolling_cells)

    def _repaint_scrolling_cells(self):
        self._viewport.update(self._dirty)
        self._dirty = QRegion()

    def paint(self, painter, option, index):
        colored = index.data(_STATUS_ROLE)
        scrolling = index.data(_SCROLL_ROLE)
        if colored is None and scrolling is None:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        area = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        area.adjust(3, 0, -3, 0)
        fm = opt.fontMetrics
        text, started, prefix = scrolling if scrolling else ("", 0, "")
        width = fm.horizontalAdvance(text)
        if colored is None and width <= area.width():
            super().paint(painter, option, index)
            return
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        if area.isEmpty():
            return
        color, label, status_text = colored if colored else (None, "", "")
        if fm.horizontalAdvance(status_text) > area.width():
            status_text = fm.elidedText(label, Qt.TextElideMode.ElideRight, area.width())
        # 横屏组合列只移动载具名，给击杀数、分隔符和状态留出固定空间。
        suffix = "·" if prefix else ""
        status_space = fm.horizontalAdvance(status_text)
        prefix = fm.elidedText(prefix, Qt.TextElideMode.ElideRight, area.width() - status_space)
        prefix_width = fm.horizontalAdvance(prefix)
        if prefix_width + fm.horizontalAdvance(suffix) + status_space >= area.width():
            suffix = ""
        vehicle_space = area.width() - prefix_width - fm.horizontalAdvance(suffix) - status_space
        text_space = min(width, max(0, vehicle_space))
        painter.save()
        painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
        painter.setFont(opt.font)
        text_color = opt.palette.color(QPalette.ColorRole.Text)
        if opt.state & QStyle.StateFlag.State_Selected:
            text_color = QColor(theme.ACCENT)
        painter.setPen(text_color)
        if prefix:
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, prefix)
            area.setLeft(area.left() + prefix_width)
        if draw_scrolling_text(painter, area.adjusted(0, 0, text_space - area.width(), 0), text, width, started):
            self._dirty += option.rect
            if not self._timer.isActive():
                self._timer.start()
        area.setLeft(area.left() + text_space)
        if suffix:
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, suffix)
            area.setLeft(area.left() + fm.horizontalAdvance(suffix))
        if color:
            painter.setPen(QColor(color))
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter, status_text)
        painter.restore()


class RosterPanel(QWidget):
    clear_requested = Signal()
    export_requested = Signal()
    alive_only_changed = Signal(bool)        # 主窗口据此把偏好写进 ui_state.json
    highlight_killers_changed = Signal(bool)
    nation_assist_changed = Signal(bool)     # 载具系别辅助识别开关
    online_rating_changed = Signal(bool)     # 联网评分开关（默认关）
    name_width_changed = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._roster = None
        self._my_nick = ""
        self._alive_only = False
        self._highlight_killers = False
        self._nation_assist = False
        self._nation_locked = False
        self._online_rating = False
        self._rating_source = None               # 名字 -> PlayerRating | None
        self._hidden_left = 0
        self._portrait = False
        self._split_teams = False
        self._scroll_starts: dict[tuple[str, str], float] = {}

        v = self._layout = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)

        self.hint = QLabel(tr("未设置游戏昵称"))
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color:{theme.HINT_WARN};")
        v.addWidget(self.hint)

        row = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr("过滤昵称/载具…"))
        self.filter_edit.textChanged.connect(self._refresh)
        row.addWidget(self.filter_edit, 1)
        b_export = QPushButton(tr("导出"))
        b_export.clicked.connect(self.export_requested.emit)
        b_clear = QPushButton(tr("清空"))
        b_clear.clicked.connect(self._on_clear)
        for b in (b_export, b_clear):
            row.addWidget(b)
        v.addLayout(row)

        row2 = QHBoxLayout()
        self.alive_chk = QCheckBox(tr("隐藏已离场"))
        self.alive_chk.setToolTip(tr("重生中的玩家仍显示"))
        self.alive_chk.toggled.connect(self._on_alive_toggled)
        row2.addWidget(self.alive_chk)
        self.highlight_killers_chk = QCheckBox(tr("高亮击毁过我的玩家"))
        self.highlight_killers_chk.setToolTip(tr("名字以亮橙色加粗显示，持续到本局结束"))
        self.highlight_killers_chk.toggled.connect(self._on_highlight_killers_toggled)
        row2.addWidget(self.highlight_killers_chk)
        self.rating_chk = QCheckBox(tr("联网评分"))
        self.rating_chk.setToolTip(tr("开启后把本局识别到的玩家昵称发送到 ThunderSkill 查询公开战绩，"
                                      "显示历史评级 S/A/B/C。— 查无资料，未评表示有档案但无可用评级，! 查询失败。"
                                      "默认关闭，结果只保留在本局内存。右键昵称可手动查战绩。"))
        self.rating_chk.toggled.connect(self._on_online_rating_toggled)
        row2.addWidget(self.rating_chk)
        row2.addStretch(1)
        v.addLayout(row2)
        self.rating_status = QLabel()
        self.rating_status.setStyleSheet(f"color:{theme.DIM};")
        self.rating_status.setWordWrap(True)
        self.rating_status.hide()
        v.addWidget(self.rating_status)

        self.nation_chk = QCheckBox(tr("阵营识别"))
        self.nation_chk.setToolTip(tr("根据载具系别辅助判断未知玩家的阵营（默认关闭）"))
        self.nation_chk.toggled.connect(self._on_nation_assist_toggled)
        row.insertWidget(1, self.nation_chk)
        # 本局一旦因"交战双方同系"锁停, 就在面板上明说, 不让开关看起来还在生效。
        self.nation_hint = QLabel(tr("本局阵营识别已停用：交战双方出现同系载具。"))
        self.nation_hint.setWordWrap(True)
        self.nation_hint.setStyleSheet(f"color:{theme.HINT_WARN};")
        self.nation_hint.hide()
        v.addWidget(self.nation_hint)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([tr("昵称"), tr("击杀 · 载具 · 状态")])
        self.tree.header().setStretchLastSection(False)   # 默认 True 会把两列平均分掉, 固定宽度失效
        # 名字列可拖动，余下宽度给第二列。
        self.tree.header().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tree.setColumnWidth(0, 150)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(4)      # 限制子项缩进。
        self.tree.itemClicked.connect(self._on_item_clicked)   # 点名字即展开该玩家的载具
        self.tree.setItemDelegate(RosterDelegate(self.tree))
        self.tree.header().sectionResized.connect(self._on_column_resized)
        v.addWidget(self.tree, 1)

        self._teams = QWidget()
        teams_row = QHBoxLayout(self._teams)
        teams_row.setContentsMargins(0, 0, 0, 0)
        teams_row.setSpacing(6)
        self.team_trees = {}
        self.team_labels = {}
        for side in ("friend", "enemy"):
            column = QVBoxLayout()
            column.setSpacing(3)
            label = QLabel(tr(TEAM_LABELS[side]))
            label.setWordWrap(True)
            label.setStyleSheet(f"color: {TEAM_COLORS[side]}; font-weight: bold; padding-left: 4px;")
            column.addWidget(label)
            team_tree = QTreeWidget()
            team_tree.setHeaderLabels([tr("昵称"), tr("载具"), tr("击杀"), tr("状态")])
            team_tree.setUniformRowHeights(True)
            team_tree.setIndentation(4)
            team_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            team_tree.itemClicked.connect(self._on_item_clicked)
            team_tree.setItemDelegate(RosterDelegate(team_tree))
            header = team_tree.header()
            header.setStretchLastSection(False)
            header.setMinimumSectionSize(24)
            for i in (0, 1):
                header.setSectionResizeMode(i, QHeaderView.Stretch)
            for i in (2, 3):
                header.setSectionResizeMode(i, QHeaderView.ResizeToContents)
            column.addWidget(team_tree, 1)
            teams_row.addLayout(column, 1)
            self.team_trees[side] = team_tree
            self.team_labels[side] = label
        self._teams.hide()
        v.addWidget(self._teams, 1)
        for tree in (self.tree, *self.team_trees.values()):
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(lambda pos, t=tree: self._player_menu(t, pos))

        footer = QHBoxLayout()
        self.count_lbl = QLabel(tr("0 人"))
        self.count_lbl.setWordWrap(True)
        footer.addWidget(self.count_lbl, 1)
        self.unknown_button = QPushButton()
        self.unknown_button.setCheckable(True)
        self.unknown_button.toggled.connect(self._sync_list_visibility)
        self.unknown_button.hide()
        footer.addWidget(self.unknown_button)
        v.addLayout(footer)

        self._map_counts: tuple[int, int] = (0, 0)     # 地图上的友/敌单位数(由主窗口喂)
        self._count_total = 0
        self._filter_empty = False

    # ------------------------------------------------------------------ public
    def set_name_width(self, width: int) -> None:
        self.tree.setColumnWidth(0, width)

    def _on_column_resized(self, column: int, _old: int, width: int) -> None:
        if column == 0:
            self.name_width_changed.emit(width)

    def set_portrait(self, active: bool) -> None:
        if self._portrait != active:
            self._portrait = active
            self._split_teams = self._can_split_teams()
            self._layout.setSpacing(4 if active else -1)
            self.hint.setVisible(not active)
            self._refresh()

    def _can_split_teams(self) -> bool:
        if not self._portrait:
            return False
        metrics = self.fontMetrics()
        status_width = max(metrics.horizontalAdvance(tr(label) + " 00:00") for label in STATUS_LABELS.values())
        # 每队还需给昵称、载具、击杀和树控件边距留空间。
        return self.width() >= 2 * (status_width + 126) + 14

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        split = self._can_split_teams()
        if self._split_teams != split:
            self._split_teams = split
            self._refresh()

    def set_roster(self, roster, my_nick: str = "") -> None:
        if roster is not self._roster:
            self._scroll_starts.clear()
        self._roster = roster
        self._my_nick = (my_nick or "").strip()
        assist = getattr(roster, "nation_assist", None)
        if isinstance(assist, bool):
            self._nation_assist = assist
        if self._my_nick:
            self.hint.setText(tr('我：{0}', self._my_nick))
            self.hint.setToolTip(tr("根据本局击杀记录判断阵营与状态"))
            self.hint.setStyleSheet(f"color:{theme.HINT_OK};")
        else:
            self.hint.setText(tr("未设置游戏昵称"))
            self.hint.setToolTip(tr("点击右上方“设置昵称”后可判断敌友"))
            self.hint.setStyleSheet(f"color:{theme.HINT_WARN};")
        self._refresh()

    def alive_only(self) -> bool:
        return self._alive_only

    def set_alive_only(self, value: bool, persist: bool = False) -> None:
        value = bool(value)
        if value == self._alive_only:
            return
        self._alive_only = value
        self.alive_chk.blockSignals(True)
        self.alive_chk.setChecked(value)
        self.alive_chk.blockSignals(False)
        if persist:
            self.alive_only_changed.emit(value)
        self._refresh()

    def _on_alive_toggled(self, value: bool) -> None:
        self._alive_only = bool(value)
        self.alive_only_changed.emit(bool(value))
        self._refresh()

    def highlight_killers(self) -> bool:
        return self._highlight_killers

    def set_highlight_killers(self, value: bool) -> None:
        self._highlight_killers = bool(value)
        self.highlight_killers_chk.blockSignals(True)
        self.highlight_killers_chk.setChecked(self._highlight_killers)
        self.highlight_killers_chk.blockSignals(False)
        self._refresh()

    def _on_highlight_killers_toggled(self, value: bool) -> None:
        self._highlight_killers = bool(value)
        self.highlight_killers_changed.emit(self._highlight_killers)
        self._refresh()

    def nation_assist(self) -> bool:
        return self._nation_assist

    def set_nation_assist(self, value: bool, persist: bool = False) -> None:
        """同步偏好/名单状态; persist=True 时才通知主窗口落盘。"""
        value = bool(value)
        self._nation_assist = value
        if persist:
            self.nation_assist_changed.emit(value)
        self._refresh()

    def _on_nation_assist_toggled(self, value: bool) -> None:
        self._nation_assist = bool(value)
        self.nation_assist_changed.emit(self._nation_assist)
        self._refresh()

    def online_rating(self) -> bool:
        return self._online_rating

    def set_online_rating(self, enabled: bool, source=None) -> None:
        """同步联网评分开关和查询结果来源（不触发保存）。"""
        self._online_rating = bool(enabled)
        self._rating_source = source if self._online_rating else None
        self.rating_chk.blockSignals(True)
        self.rating_chk.setChecked(self._online_rating)
        self.rating_chk.blockSignals(False)
        if not self._online_rating:
            self.rating_status.clear()
            self.rating_status.hide()
        self._refresh()

    def set_rating_status(self, text: str) -> None:
        self.rating_status.setText(text if self._online_rating else "")
        self.rating_status.setVisible(bool(self._online_rating and text))

    def _on_online_rating_toggled(self, value: bool) -> None:
        self._online_rating = bool(value)
        if not self._online_rating:
            self._rating_source = None
            self.rating_status.clear()
        self.online_rating_changed.emit(self._online_rating)
        self._refresh()

    def _rating_for(self, display: str):
        if not self._online_rating or self._rating_source is None:
            return None
        return self._rating_source(display)

    def _sync_nation_state(self) -> None:
        locked = bool(getattr(self._roster, "nation_locked", False))
        self._nation_locked = locked
        self.nation_chk.blockSignals(True)
        self.nation_chk.setChecked(self._nation_assist)
        self.nation_chk.blockSignals(False)
        self.nation_chk.setText(tr("阵营识别（本局已停用）") if locked else tr("阵营识别"))
        tip = (tr("本局交战双方出现过同系载具，系别辅助已整局停用，避免把敌人猜成友军。")
               if locked else tr("根据载具系别辅助判断未知玩家的阵营（默认关闭）"))
        self.nation_chk.setToolTip(tip)
        self.nation_hint.setVisible(locked and self._nation_assist)

    def _on_clear(self) -> None:
        self.clear_requested.emit()
        self._refresh()

    def _player_menu(self, tree, pos) -> None:
        item = tree.itemAt(pos)
        nick = item.data(0, _NICK_ROLE) if item is not None else None
        if not nick:
            return
        # 名单会定时刷新，菜单弹出前取出昵称，不再访问原来的行。
        menu = QMenu()
        copy = menu.addAction(tr("复制游戏昵称"))
        official = menu.addAction(tr("在战雷官网查看玩家资料"))
        shark = menu.addAction(tr("复制昵称并打开 StatShark"))
        action = menu.exec(tree.viewport().mapToGlobal(pos))
        if action in (copy, shark):
            QApplication.clipboard().setText(nick)
        if action == official:
            QDesktopServices.openUrl(QUrl("https://warthunder.com/en/community/userinfo/?nick="
                                          + quote(nick, safe="")))
        elif action == shark:
            QDesktopServices.openUrl(QUrl("https://statshark.net/"))

    def _on_item_clicked(self, item, _col: int = 0) -> None:
        """点玩家名字 -> 向下展开它的载具明细(再点收起)。"""
        if item is not None and item.childCount():
            item.setExpanded(not item.isExpanded())

    def set_map_counts(self, friend: int = 0, enemy: int = 0) -> None:
        """地图上的友/敌单位数 —— 用来解释"识别到的人数"为什么和局内人数不一样。"""
        self._map_counts = (int(friend or 0), int(enemy or 0))
        self._update_label()

    def _update_label(self) -> None:
        if self._filter_empty:
            self.count_lbl.setText(tr("0 人（过滤无匹配）"))
            return
        f, e = self._map_counts
        txt = (tr('{0} 人（含重生中）· 已隐藏 {1} 人（离场）', self._count_total, self._hidden_left)
               if self._alive_only else tr('{0} 人（文案识别，含我）', self._count_total))
        if f or e:
            txt += tr(' · 地图 友 {0}/敌 {1}', f, e)
        self.count_lbl.setText(txt + tr("（仅本局）"))

    # ------------------------------------------------------------------ render
    def _keep(self, r, display: str, needle: str) -> bool:
        if not self._match(r, display, needle):
            return False
        # 只隐藏明确离场的玩家，保留重生中的玩家。
        if self._alive_only and r.status_of(display) == "left":
            return False
        return True

    def _scroll_text(self, item, column: int, player: str, text: str, prefix: str = "") -> None:
        # 名单因击杀等变化重建时，已显示的名字沿用原来的滚动时间。
        started = self._scroll_starts.setdefault((player, text), time.monotonic())
        item.setData(column, _SCROLL_ROLE, (text, started, prefix))

    def _row(self, r, display: str, side: str, *, separate: bool = False) -> QTreeWidgetItem:
        """默认列: 昵称 | 击杀数 · 当前载具 · 状态。

        行内子项显示击毁的各类载具及其数量。
        """
        st = r.stats(display)
        status = st.get("status", "unknown")
        # 重生中: 当前载具未知(死时那架是历史, 明细子项里还留着), 主列显示 ?
        veh = "?" if status == "killed" else (st.get("current_vehicle") or "?")
        count = st.get("kill_count", 0)
        status_label = tr(STATUS_LABELS.get(status, status))
        status_text = status_label
        if st.get("status_time"):
            t = float(st["status_time"])
            status_text += f" {int(t // 60):02d}:{int(t % 60):02d}"
        color = theme.ROSTER_STATUS_COLORS.get(status, theme.DIM)
        rating = self._rating_for(display)
        # 查询中不显示标记，返回后区分评级、无资料、未评级和查询失败。
        name_text = f"{display} [{rating.badge}]" if rating is not None and rating.badge else display
        if separate:
            item = QTreeWidgetItem([name_text, veh, str(count), status_text])
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignCenter)
            status_column = 3
            self._scroll_text(item, 1, display, veh)
        else:
            kills = tr('击杀 {0}', count)
            item = QTreeWidgetItem([name_text, "·".join((kills, veh, status_text))])
            status_column = 1
            self._scroll_text(item, 1, display, veh, kills + "·")
        self._scroll_text(item, 0, display, name_text)
        item.setData(0, _NICK_ROLE, lookup_nick(display))
        item.setData(status_column, _STATUS_ROLE, (color, status_label, status_text))
        if separate:
            item.setForeground(status_column, _color(color))
        tip = f"{display} · {veh} · {status_text}"
        if self._nation_assist and r.assisted_by_nation(display):
            tip += '\n' + tr('阵营由载具系别推断，尚未确认')
        if self._online_rating:
            tip += '\n' + rating_tooltip(rating)
        tip += '\n' + tr("右键昵称可手动查战绩")
        # 点选玩家姓名后展开行内载具明细。
        detail = r.kills_detail(display) if hasattr(r, "kills_detail") else []
        for vehicle, n in detail:
            child = QTreeWidgetItem(["", vehicle, str(n)]) if separate else QTreeWidgetItem(
                [vehicle, tr('击杀 {0}', n)])
            self._scroll_text(child, 1 if separate else 0, display, vehicle)
            if separate:
                child.setTextAlignment(2, Qt.AlignmentFlag.AlignCenter)
            for col in range(child.columnCount()):
                child.setForeground(col, _color(theme.DIM))
                child.setToolTip(col, tr('{0} · 击杀 {1}', vehicle, n))
            item.addChild(child)
        item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        item.setExpanded(False)
        dim = _DIM.get(status)
        name_color = _SELF_NAME_COLOR if side == "me" else theme.TEXT
        item.setForeground(0, _color(dim or name_color))
        if dim and not separate:
            item.setForeground(1, _color(dim))
        # killed_me 累计保留于本局 Roster，不随阵亡、重生或更换载具清除。
        if self._highlight_killers and side != "me" and st.get("killed_me"):
            item.setForeground(0, _color(_KILLER_COLOR))
            item.setBackground(0, _color(_KILLER_BACKGROUND))
            font = item.font(0)
            font.setBold(True)
            item.setFont(0, font)
            tip = tr('{0}\n本局击毁过你 {1} 次', tip, st['killed_me'])
        for col in range(item.columnCount()):
            item.setToolTip(col, tip)
        return item

    def _match(self, r, display: str, needle: str) -> bool:
        if not needle:
            return True
        return needle in display.lower() or needle in " ".join(r.vehicles(display)).lower()

    def _bold_root(self, title: str) -> QTreeWidgetItem:
        root = QTreeWidgetItem([title, ""])
        root.setFlags(root.flags() & ~Qt.ItemIsSelectable)
        f = root.font(0)
        f.setBold(True)
        root.setFont(0, f)
        return root

    def _refresh(self) -> None:
        self._sync_nation_state()
        r = self._roster
        self.tree.clear()
        for team_tree in self.team_trees.values():
            team_tree.clear()
        self._hidden_left = 0
        if r is None:
            self.count_lbl.setText(tr("0 人"))
            self._sync_list_visibility()
            return
        needle = self.filter_edit.text().strip().lower()
        names = r.display_names() if hasattr(r, "display_names") else r.names()
        displayed = set(names)
        my_names = set(r.roster("me"))
        total = 0
        for side, title in TEAM_LABELS.items():
            candidates = list(r.roster(side))
            if side == "friend":
                candidates.extend(my_names)
            rows = [d for d in candidates if d in displayed and self._keep(r, d, needle)]
            size = str(len(rows)) if len(rows) == len(candidates) else f"{len(rows)}/{len(candidates)}"
            team_title = f"{tr(title)} ({size})"
            weights = team_weights(r, candidates) if hasattr(r, "used_vehicles") else ""
            hint = tr("每人按本局已识别最高权重统计一次，包含已离场玩家。? 表示权重不确定。")
            if weights:
                hint = weights + "\n" + hint
            if self._split_teams:
                self.team_labels[side].setText((team_title + "   " + weights).rstrip())
                self.team_labels[side].setToolTip(hint)
            if not rows:
                continue
            total += len(rows)
            root = None
            if not self._split_teams:
                root = self._bold_root(team_title)
                root.setForeground(0, _color(TEAM_COLORS[side]))
                root.setText(1, weights)
                root.setToolTip(0, hint)
                root.setToolTip(1, hint)
                if weights:
                    self._scroll_text(root, 1, side, weights)
                self.tree.addTopLevelItem(root)
            # 组内按状态排列。
            # alive/killed 都算"状态已知且还在场"(killed 显示为"重生中", 面板里不消失) ⇒ 同一组;
            # 状态未知排在明确离场之前，同一状态按击杀数降序排列。
            order = ("alive", "killed", "unknown", "left")

            def _rank(name: str, _r=r, _o=order) -> tuple:
                st = _r.status_of(name)
                gi = _o.index(st) if st in _o else len(_o)
                try:                                  # 组内按击杀数降序。
                    k = int(_r.stats(name).get("kill_count") or 0)
                except (TypeError, ValueError):
                    k = 0
                return (gi, -k, name.lower())         # 同击杀数再按名字, 顺序才稳定

            for d in sorted(rows, key=_rank):
                item = self._row(r, d, "me" if d in my_names else side, separate=self._split_teams)
                if root is None:
                    self.team_trees[side].addTopLevelItem(item)
                else:
                    root.addChild(item)
            if root is not None:
                root.setExpanded(True)

        # 未定阵营: 按存活状态加分隔行(同级, 不再多缩一级)
        groups = r.by_status(_UNKNOWN)
        shown = {s: [d for d in g if self._keep(r, d, needle)] for s, g in groups.items()}
        shown = {s: v for s, v in shown.items() if v}
        unknown_count = sum(len(group) for group in shown.values())
        if unknown_count:
            total += unknown_count
            root = self._bold_root(tr('未定阵营 ({0})', unknown_count))
            self.tree.addTopLevelItem(root)
            for status in STATUS_ORDER:
                rows = shown.get(status)
                if not rows:
                    continue
                if len(shown) > 1:                  # 只剩一组时分隔行没意义; 存活+重生中并存时要留
                    head = QTreeWidgetItem([f"— {tr(STATUS_LABELS[status])} ({len(rows)}) —", ""])
                    head.setFlags(head.flags() & ~Qt.ItemIsSelectable)
                    head.setForeground(0, _color("#9a9a9e"))
                    root.addChild(head)
                for d in sorted(rows, key=str.lower):
                    root.addChild(self._row(r, d, _UNKNOWN))
            root.setExpanded(True)

        self._count_total = total
        if self._alive_only:
            self._hidden_left = sum(1 for n in names if r.status_of(n) == "left")
        self._filter_empty = bool(needle and total == 0)
        # 隐藏离场时, 把"被藏起来的人"明写在列表末尾 —— 否则下方一片空白, 看着像"显示不全"
        if not self._split_teams and self._hidden_left > 0:
            tip = QTreeWidgetItem([tr('— 已隐藏 {0} 人（已离场，取消勾选可见）—', self._hidden_left), ""])
            tip.setFlags(tip.flags() & ~Qt.ItemIsSelectable)
            tip.setForeground(0, _color("#7d6f96"))
            self.tree.addTopLevelItem(tip)
        self.unknown_button.setText(tr('未定阵营 ({0})', unknown_count))
        self.unknown_button.setVisible(self._split_teams and unknown_count > 0)
        if not unknown_count:
            self.unknown_button.setChecked(False)
        self._sync_list_visibility()
        self._update_label()

    def _sync_list_visibility(self, _checked=False) -> None:
        teams = self._split_teams and not self.unknown_button.isChecked()
        self._teams.setVisible(teams)
        self.tree.setVisible(not teams)

    def hidden_left(self) -> int:
        """勾选"隐藏已离场"时被藏起来的人数(只统计 left; 重生中不藏)。"""
        return self._hidden_left


def _color(hex_str: str) -> QBrush:
    return QBrush(QColor(hex_str))
