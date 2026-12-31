"""个人分房历史，筛选和百分比都按局计算。"""
from __future__ import annotations

from collections import Counter
import logging

from PySide6.QtCore import QDate, Qt, QSignalBlocker, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QFrame, QHeaderView, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QMenu,
)

from ..agent.squad_tier import format_br, LEADER, CONSCRIPT, UNKNOWN, MODES
from ..agent.tier_history import TIERS
from ..agent.vehicle_names import TIGRIS, vehicle_keys
from ..i18n import tr
from . import theme

NATIONS = dict(usa="美国", germany="德国", ussr="苏联", britain="英国", japan="日本",
               china="中国", italy="意大利", france="法国", sweden="瑞典", israel="以色列")
COLORS = (theme.OK, theme.FRIEND, theme.ACCENT, "#ff7d88")


def percent(n, total):
    return f"{n/total:.1%}" if total else "—"


def nation_name(code):
    return tr(NATIONS.get(code, UNKNOWN))


def vehicle_labels(row):
    # 同一型号的遥测 ID 和不同版本的短名共用一个筛选项。悬停仍能查看原文。
    return tuple(dict.fromkeys(tr("匈牙利虎（Tigris）") if TIGRIS in vehicle_keys(v) else v
                               for v in row.vehicles))


def result(row):
    if row.tier != UNKNOWN:
        return tr(row.tier)
    if row.group != UNKNOWN:
        return tr("{0} · 待细分", tr(row.group))
    return tr(UNKNOWN)


class TierDialog(QDialog):
    rule_changed = Signal(bool)
    corrected = Signal(int, str)

    def __init__(self, history, nick, parent=None, arcade=False):
        super().__init__(parent)
        self.history, self.nick = history, nick
        self.rows = []
        self._all_dates = True
        self.setWindowTitle(tr("个人分房统计"))
        self.resize(990, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 14)
        layout.setSpacing(11)
        header = QHBoxLayout()
        title = QLabel(tr("个人分房统计"))
        title.setStyleSheet("font-weight:700;font-size:19px")
        header.addWidget(title)
        name = QLabel(nick or tr("未设置游戏昵称"))
        name.setTextFormat(Qt.PlainText)
        name.setStyleSheet(f"color:{theme.ACCENT}")
        header.addWidget(name)
        header.addStretch()
        header.addWidget(QLabel(tr("实战查表")))
        self.rule = QComboBox()
        self.rule.addItems([tr("历史"), tr("街机")])
        self.rule.setCurrentIndex(int(arcade))
        self.rule.setToolTip(tr("空陆自动判断。此项设置本局及后续对局的查表规则，不改变以往对局。"))
        self.rule.currentIndexChanged.connect(lambda i: self.rule_changed.emit(bool(i)))
        header.addWidget(self.rule)
        header.addSpacing(12)
        self.summary = QLabel()
        header.addWidget(self.summary)
        layout.addLayout(header)

        filters = QHBoxLayout()
        self.vehicle, self.br, self.nation = QComboBox(), QComboBox(), QComboBox()
        self.mode = QComboBox()
        for combo, size in ((self.mode, 3), (self.vehicle, 4), (self.br, 2), (self.nation, 2)):
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            combo.setMinimumWidth(92)
            filters.addWidget(combo, size)
            combo.currentIndexChanged.connect(self.refresh)
        self.start, self.end = QDateEdit(), QDateEdit()
        for date in (self.start, self.end):
            date.setCalendarPopup(True)
            date.setDisplayFormat("yyyy-MM-dd")
            date.setMinimumWidth(120)
            date.setStyleSheet(f"QDateEdit {{ background:{theme.RAISED}; padding:4px; border:1px solid {theme.BORDER};border-radius:4px }}")
            date.setDate(QDate.currentDate())
            date.dateChanged.connect(self._changed_dates)
        filters.addWidget(self.start)
        filters.addWidget(QLabel("–"))
        filters.addWidget(self.end)
        reset = QPushButton(tr("重置"))
        reset.clicked.connect(self.reset_filters)
        filters.addWidget(reset)
        layout.addLayout(filters)

        self.rates = QLabel()
        self.rates.setStyleSheet("font-size:16px; font-weight:600")
        layout.addWidget(self.rates)
        self.cards = []
        cards = QHBoxLayout()
        for label, desc, color in zip(TIERS, ("最高权重", "低一档", "低两档", "低三档及以上"), COLORS):
            card = QFrame()
            card.setObjectName("tierCard")
            card.setStyleSheet(f"QFrame#tierCard {{ background:{theme.PANEL};border-top:3px solid {color};"
                               "border-radius:5px } QLabel {background:transparent}")
            column = QVBoxLayout(card)
            column.setContentsMargins(12, 10, 12, 10)
            label_widget = QLabel(tr(label))
            label_widget.setStyleSheet(f"color:{color};font-size:15px;font-weight:600")
            column.addWidget(label_widget)
            value = QLabel()
            value.setStyleSheet("font-size:20px;font-weight:600")
            column.addWidget(value)
            foot = QLabel(tr(desc))
            foot.setStyleSheet(f"color:{theme.DIM}")
            column.addWidget(foot)
            self.cards.append(value)
            cards.addWidget(card, 1)
        layout.addLayout(cards)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color:{theme.DIM}")
        layout.addWidget(self.info)

        table = self.table = QTreeWidget()
        table.setRootIsDecorated(False)
        table.setUniformRowHeights(True)
        table.setAlternatingRowColors(True)
        table.setHeaderLabels([tr(x) for x in ("对局时间", "我的载具", "国家", "本人 BR", "全场最高 BR", "分房", "模式")])
        table.setContextMenuPolicy(Qt.CustomContextMenu)
        table.customContextMenuRequested.connect(self._mode_menu)
        hdr = table.header()
        hdr.setStretchLastSection(False)
        for i in range(7):
            hdr.setSectionResizeMode(i, QHeaderView.Stretch if i == 1 else QHeaderView.ResizeToContents)
        table.setStyleSheet("QTreeWidget::item {padding:5px 7px}")
        layout.addWidget(table, 1)
        self.note = QLabel(tr("按已出场载具估算。陆战历史按飞机陆战权重，陆战街机不计支援机。空战街机仅显示已见最高权重。* 表示推定，右键可更正。"))
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color:{theme.DIM}")
        layout.addWidget(self.note)

    def reload(self):
        try:
            self.rows = self.history.read(self.nick)
        except Exception:
            logging.exception("Reading battle tiers")
            self.info.setText(tr("分房统计读取失败，请检查数据目录。"))
            return
        modes = [(tr("空战"), "air"), (tr("陆战"), "ground")]
        modes.extend((tr(label), key) for key, label in MODES.items())
        if any(not b.mode for b in self.rows):
            modes.append((tr("模式未知"), "unknown"))
        fields = (
            (self.mode, "全部模式", modes),
            (self.vehicle, "车型不限", [(s, s) for s in sorted({s for b in self.rows for s in vehicle_labels(b)})]),
            (self.br, "全部权重", [(format_br(s), format_br(s)) for s in
                                  sorted({b.mine for b in self.rows}, key=lambda s: s or (0, 0), reverse=True)]),
            (self.nation, "全部国家", [(nation_name(s), s) for s in sorted({b.nation for b in self.rows})]),
        )
        for combo, title, options in fields:
            previous = combo.currentData()
            with QSignalBlocker(combo):
                combo.clear()
                combo.addItem(tr(title))
                for name, data in options:
                    combo.addItem(name, data)
                if previous is not None:
                    combo.setCurrentIndex(max(0, combo.findData(previous)))
        if self._all_dates:
            self.full_range()
        self.refresh()

    @staticmethod
    def first_date(rows):
        return QDate.fromString(rows[-1].stamp[:10], "yyyy-MM-dd") if rows else QDate.currentDate()

    def full_range(self):
        self._all_dates = True
        with QSignalBlocker(self.start), QSignalBlocker(self.end):
            self.start.setDate(self.first_date(self.rows))
            self.end.setDate(QDate.currentDate())

    def _changed_dates(self):
        self._all_dates = False
        self.refresh()

    def reset_filters(self):
        self.full_range()
        for combo in (self.mode, self.vehicle, self.br, self.nation):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(0)
        self.refresh()

    def _mode_menu(self, pos):
        item = self.table.itemAt(pos)
        if not item:
            return
        row = item.data(0, Qt.UserRole)
        if not row.profiles:
            return
        menu = QMenu(self)
        menu.addSection(tr("更正对局模式"))
        for mode, label in MODES.items():
            action = menu.addAction(tr(label))
            action.setData(mode)
            action.setCheckable(True)
            action.setChecked(row.mode == mode)
        selected = menu.exec(self.table.viewport().mapToGlobal(pos))
        if selected:
            self.correct_mode(row.row_id, selected.data())
        menu.deleteLater()

    def correct_mode(self, key, mode):
        try:
            if not self.history.correct_mode(self.nick, key, mode):
                raise ValueError(mode)
        except Exception:
            logging.exception("Changing battle mode")
            self.info.setText(tr("分房统计保存失败，请检查数据目录。"))
            return
        self.corrected.emit(key, mode)
        self.reload()

    def refresh(self):
        mode = self.mode.currentData()
        vehicle, br, nation = (c.currentData() for c in (self.vehicle, self.br, self.nation))
        start, end = (d.date().toString("yyyy-MM-dd") for d in (self.start, self.end))
        rows = [b for b in self.rows if start <= b.stamp[:10] <= end
                and (not mode or mode in ((b.mode or "unknown"), b.mode.split("_")[0]))
                and (not vehicle or vehicle in vehicle_labels(b))
                and (not br or br == format_br(b.mine))
                and (nation is None or nation == b.nation)]
        self.summary.setText(tr("共 {0} 局", len(rows)))
        groups = Counter(b.group for b in rows)
        known = len(rows) - groups[UNKNOWN]
        counts = Counter(b.tier for b in rows)
        detailed = len(rows) - counts[UNKNOWN]
        self.rates.setText(tr("班长率 {0}（{1} 局）　壮丁率 {2}（{3} 局）",
                              percent(groups[LEADER], known), groups[LEADER],
                              percent(groups[CONSCRIPT], known), groups[CONSCRIPT]))
        for label, card in zip(TIERS, self.cards):
            card.setText(tr("{0} 局  ·  {1}", counts[label], percent(counts[label], detailed)))
        text = tr("总比例按 {0} 局计算，四档占比按 {1} 局计算。待细分 {2} 局，未知 {3} 局。",
                  known, detailed, known - detailed, groups[UNKNOWN])
        if not rows:
            text = tr("暂无符合条件的对局") if self.rows else tr("等待识别载具和玩家交战记录")
        self.info.setText(text)
        table = self.table
        scroll = table.verticalScrollBar().value()
        table.setUpdatesEnabled(False)
        table.clear()
        for b in rows:
            label = tr(MODES.get(b.mode, UNKNOWN)) + ("*" if b.evidence == "estimate" else "")
            item = QTreeWidgetItem([b.stamp[:16].replace("T", " "), " / ".join(vehicle_labels(b)) or "—",
                                    nation_name(b.nation), format_br(b.mine), format_br(b.top), result(b), label])
            item.setData(0, Qt.UserRole, b)
            item.setToolTip(6, tr({"manual": "手动指定", "replay": "本地回放核对",
                                   "estimate": "按战场和查表设置推定"}.get(b.evidence, UNKNOWN)))
            item.setToolTip(1, " / ".join(b.vehicles) or "—")
            item.setToolTip(0, tr("历史播报导入") if b.source == "hud" else tr("终端记录"))
            color = COLORS[TIERS.index(b.tier)] if b.tier in TIERS else theme.DIM
            item.setForeground(5, QColor(color))
            if b.tier == UNKNOWN:
                item.setToolTip(5, tr("本人权重未识别") if not b.mine else tr("同名载具的权重范围跨越多个档位"))
            table.addTopLevelItem(item)
        table.setUpdatesEnabled(True)
        table.verticalScrollBar().setValue(scroll)
