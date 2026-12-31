"""回放热力图筛选与统计面板。

这里只负责收集筛选条件、显示统计结果，不读取回放文件，也不直接操作地图图层。
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from typing import Any, Optional

from PySide6.QtCore import QRectF, QSize, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .heatmap_panel import _HeatmapSlider


class _BattleRatingSpin(QDoubleSpinBox):
    """每整数区间有三档，显示为 .0、.3、.7。"""

    @staticmethod
    def _rating(index):
        return round(index / 3, 1)

    def stepBy(self, steps):
        self.interpretText()
        self.setValue(self._rating(round(self.value() * 3) + steps))

    def valueFromText(self, text):
        return self._rating(round(super().valueFromText(text) * 3))

    def setValue(self, value):
        super().setValue(self._rating(round(value * 3)))

_TYPE_LABELS = ("轻坦", "中坦", "重坦", "坦歼", "防空")


def _fmt_mmss(seconds: int) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _shape_icon(shape: str, color: str, size: int = 12) -> QIcon:
    """生成图层开关前的红圆 / 蓝方图标。"""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    if shape == "circle":
        painter.drawEllipse(QRectF(1.0, 1.0, size - 2.0, size - 2.0))
    else:
        painter.drawRect(QRectF(1.5, 1.5, size - 3.0, size - 3.0))
    painter.end()
    return QIcon(pixmap)


def _format_ranking(ranking: list[tuple[str, int]]) -> str:
    lines = ["对手前三："]
    if not ranking:
        lines.append("暂无")
    else:
        for index, (name, count) in enumerate(ranking[:3], 1):
            lines.append(f"{index}. {name}  {count} 次")
    return "\n".join(lines)


class TimeRangeSlider(QWidget):
    """双端时间滑条：拖两端改变区间，拖中间整体平移。"""

    rangeChanged = Signal(int, int)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._maximum = 0
        self._lo = 0
        self._hi = 0
        self._drag: Optional[str] = None
        self._drag_offset = 0.0
        self._drag_origin_x = 0.0
        self._drag_origin_lo = 0
        self._drag_origin_hi = 0
        self._native = _HeatmapSlider(Qt.Horizontal, self)
        self._native.hide()
        self._handle_radius = self._native.style().pixelMetric(
            QStyle.PM_SliderLength, None, self._native) / 2
        self._padding = 3 + self._handle_radius

        self.setObjectName("replayTimeSlider")
        self.setFixedHeight(26)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setToolTip("拖动两端调整时间区间，拖动中间整体平移")
        self.setAccessibleName("时间区间")

    # ------------------------------------------------------------------ public
    def sizeHint(self) -> QSize:
        return QSize(220, 26)

    def minimumSizeHint(self) -> QSize:
        return QSize(80, 26)

    def minimum(self) -> int:
        return 0

    def maximum(self) -> int:
        return self._maximum

    def lo(self) -> int:
        return self._lo

    def hi(self) -> int:
        return self._hi

    def values(self) -> tuple[int, int]:
        return self._lo, self._hi

    def setMaximum(self, maximum: int) -> None:
        maximum = max(0, int(maximum))
        if maximum == self._maximum:
            return
        self._maximum = maximum
        lo = min(self._lo, maximum)
        hi = min(self._hi, maximum)
        if lo > hi:
            lo = hi
        changed = (lo, hi) != (self._lo, self._hi)
        self._lo, self._hi = lo, hi
        self.update()
        if changed:
            self.rangeChanged.emit(lo, hi)

    def setValues(self, lo: int, hi: int) -> None:
        maximum = self._maximum
        lo = max(0, min(int(round(lo)), maximum))
        hi = max(0, min(int(round(hi)), maximum))
        if lo > hi:
            lo, hi = hi, lo
        if lo == self._lo and hi == self._hi:
            return
        self._lo, self._hi = lo, hi
        self.update()
        self.rangeChanged.emit(lo, hi)

    # 兼容常见小写调用名
    def set_maximum(self, maximum: int) -> None:
        self.setMaximum(maximum)

    def set_values(self, lo: int, hi: int) -> None:
        self.setValues(lo, hi)

    # ------------------------------------------------------------------ geometry
    def _span(self) -> float:
        return max(0.0, float(self.width()) - 2.0 * self._padding)

    def _x_for_seconds(self, seconds: float) -> float:
        if self._maximum <= 0:
            return self.width() / 2.0
        ratio = max(0.0, min(float(seconds), float(self._maximum))) / float(self._maximum)
        return self._padding + self._span() * ratio

    def _seconds_float_for_x(self, x: float) -> float:
        if self._maximum <= 0 or self._span() <= 0.0:
            return 0.0
        ratio = (float(x) - self._padding) / self._span()
        ratio = max(0.0, min(1.0, ratio))
        return ratio * float(self._maximum)

    @staticmethod
    def _event_x(event) -> float:
        position = getattr(event, "position", None)
        if callable(position):
            try:
                return float(position().x())
            except Exception:  # noqa: BLE001
                pass
        return float(event.x())

    def _hit_kind(self, x: float) -> str:
        xl = self._x_for_seconds(self._lo)
        xh = self._x_for_seconds(self._hi)
        tolerance = min(self._handle_radius + 3.0, max(1.0, (xh-xl)*.33))
        dl = abs(x - xl)
        dh = abs(x - xh)
        if dl <= tolerance and dh <= tolerance:
            return "lo" if x <= (xl + xh) / 2.0 else "hi"
        if dl <= tolerance:
            return "lo"
        if dh <= tolerance:
            return "hi"
        if xl < x < xh:
            return "move"
        return "lo" if dl <= dh else "hi"

    # ------------------------------------------------------------------ paint
    def paintEvent(self, event) -> None:
        # Use the same platform groove, margins and handles as the heatmap panel.
        native = self._native
        native.resize(self.size())
        option = QStyleOptionSlider()
        native.initStyleOption(option)
        option.minimum, option.maximum = 0, self._maximum
        style = native.style()
        with QPainter(self) as painter:
            option.subControls = QStyle.SC_SliderGroove | QStyle.SC_SliderHandle
            split = round((self._x_for_seconds(self._lo) + self._x_for_seconds(self._hi)) / 2)
            # Draw each end including its native track, clipped at the selection midpoint.
            for which, value, x, width in (("lo", self._lo, 0, split),
                                            ("hi", self._hi, split, self.width()-split)):
                painter.save()
                painter.setClipRect(x, 0, width, self.height())
                option.upsideDown = which == "lo"
                option.sliderValue = option.sliderPosition = value if which == "hi" else self._maximum-value
                option.activeSubControls = (QStyle.SC_SliderHandle if self._drag in (which, "move")
                                             else QStyle.SC_None)
                style.drawComplexControl(QStyle.CC_Slider, option, painter, native)
                painter.restore()

    # ------------------------------------------------------------------ mouse
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._maximum <= 0:
            super().mousePressEvent(event)
            return
        x = self._event_x(event)
        kind = self._hit_kind(x)
        self._drag = kind
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if kind == "move":
            self._drag_origin_x = x
            self._drag_origin_lo = self._lo
            self._drag_origin_hi = self._hi
        else:
            xl = self._x_for_seconds(self._lo)
            xh = self._x_for_seconds(self._hi)
            current = self._lo if kind == "lo" else self._hi
            near_handle = abs(x - (xl if kind == "lo" else xh)) <= self._handle_radius + 3.0
            if near_handle or xl <= x <= xh:
                self._drag_offset = self._seconds_float_for_x(x) - float(current)
            else:
                # 点在区间外：直接让最近的一端跳到点击位置
                self._drag_offset = 0.0
                self._drag_to(x)
        self.update()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            self._drag_to(self._event_x(event))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._drag_to(self._event_x(event))
            self._drag = None
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _drag_to(self, x: float) -> None:
        maximum = self._maximum
        if maximum <= 0 or self._drag is None:
            return
        if self._drag == "move":
            span = self._drag_origin_hi - self._drag_origin_lo
            track_px = self._span()
            if track_px <= 0.0:
                return
            delta = (x - self._drag_origin_x) / track_px * float(maximum)
            shift = int(round(delta))
            new_lo = self._drag_origin_lo + shift
            new_lo = max(0, min(new_lo, maximum - span))
            self.setValues(new_lo, new_lo + span)
        elif self._drag == "lo":
            target = self._seconds_float_for_x(x) - self._drag_offset
            new_lo = max(0, min(int(round(target)), self._hi))
            self.setValues(new_lo, self._hi)
        elif self._drag == "hi":
            target = self._seconds_float_for_x(x) - self._drag_offset
            new_hi = max(self._lo, min(int(round(target)), maximum))
            self.setValues(self._lo, new_hi)


class ReplayPanel(QWidget):
    changed = Signal()
    clear_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("replayPanel")

        self._suppress_changed = 0
        self._side = 0
        self._max = 0
        self._lo = 0
        self._hi = 0
        self._base_min = 0.0
        self._base_max = 0.0
        self._minimum = 0.0
        self._maximum = 0.0
        self._types: set[int] = set()
        self._vehicle = ""
        self._query = ""
        self._kills = True
        self._deaths = True
        self._mode = "death"

        self._vehicles: dict[str, Any] = {}
        self._vehicle_brs: dict[str, list[float]] = {}

        self._kills_count = 0
        self._deaths_count = 0
        self._games = 0
        self._total = 0
        self._unknown = 0
        self._boxed = False
        self._heatmap_view = False
        self._ranking: list[tuple[str, int]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)
        self.main_layout = root

        # 1. 出生侧：双方 / 两侧
        side_row = QHBoxLayout()
        side_row.setContentsMargins(0, 0, 0, 0)
        side_row.setSpacing(3)
        side_caption = QLabel("出生侧")
        side_caption.setStyleSheet(f"color:{theme.DIM}; font-size:12px;")
        side_row.addWidget(side_caption)
        self.side_buttons: dict[int, QPushButton] = {}
        self._side_group = QButtonGroup(self)
        self.side_group = self._side_group
        self._side_group.setExclusive(True)
        for side_index, text in enumerate(("双方", "侧1", "侧2", "西侧", "东侧")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setFixedHeight(24)
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet("QPushButton { padding: 2px 3px; font-size: 12px; }")
            button.setToolTip("按出生侧筛选")
            self.side_buttons[side_index] = button
            button.setVisible(side_index <= 2)
            self._side_group.addButton(button, side_index)
            side_row.addWidget(button, 1)
        self.side_buttons[0].setChecked(True)
        for side_index, button in self.side_buttons.items():
            button.toggled.connect(
                lambda checked, side=side_index: self._on_side_toggled(side, checked)
            )
        root.addLayout(side_row)

        # 2. 双端时间滑条 + 时间标签 + 全局按钮
        time_layout = QVBoxLayout()
        time_layout.setContentsMargins(0, 0, 0, 0)
        time_layout.setSpacing(2)
        self.time_slider = TimeRangeSlider(self)
        self.slider = self.time_slider
        self.range_slider = self.time_slider
        self.time_slider.setMaximum(self._max)
        self.time_slider.setValues(self._lo, self._hi)
        self.time_slider.rangeChanged.connect(self._on_time_range_changed)
        time_layout.addWidget(self.time_slider)

        time_info = QHBoxLayout()
        time_info.setContentsMargins(0, 0, 0, 0)
        time_info.setSpacing(3)
        mono_style = f"font-family:{theme.MONO}; font-size:11px;"
        self.lo_label = QLabel(_fmt_mmss(self._lo))
        self.lo_label.setStyleSheet(mono_style)
        self.hi_label = QLabel(_fmt_mmss(self._hi))
        self.hi_label.setStyleSheet(mono_style)
        self.start_label = self.lo_label
        self.end_label = self.hi_label
        dash = QLabel("–")
        dash.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        self.duration_label = QLabel("时长 " + _fmt_mmss(self._hi - self._lo))
        self.duration_label.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        self.global_button = QPushButton("全局")
        self.global_button.setFixedHeight(22)
        self.global_button.setStyleSheet("QPushButton { padding: 1px 5px; font-size: 11px; }")
        self.global_button.setToolTip("时间范围设为 0 到最大时长")
        self.global_button.clicked.connect(self._on_global_clicked)
        time_info.addWidget(self.lo_label)
        time_info.addWidget(dash)
        time_info.addWidget(self.hi_label)
        time_info.addStretch(1)
        time_info.addWidget(self.global_button)
        time_layout.addLayout(time_info)
        duration_row = QHBoxLayout()
        duration_row.setContentsMargins(0, 0, 0, 0)
        duration_row.setSpacing(3)
        duration_row.addWidget(self.duration_label)
        duration_row.addStretch(1)
        time_layout.addLayout(duration_row)
        root.addLayout(time_layout)

        # 3. 权重 BR 最小 / 最大
        br_row = QHBoxLayout()
        br_row.setContentsMargins(0, 0, 0, 0)
        br_row.setSpacing(3)
        br_caption = QLabel("权重BR")
        br_caption.setStyleSheet(f"color:{theme.DIM}; font-size:12px;")
        br_row.addWidget(br_caption)
        self.min_br = _BattleRatingSpin()
        self.max_br = _BattleRatingSpin()
        for spin in (self.min_br, self.max_br):
            spin.setDecimals(1)
            spin.setKeyboardTracking(False)
            spin.setRange(0.0, 100.0)
            spin.setValue(0.0)
            spin.setMinimumWidth(0)
            spin.setMaximumWidth(78)
            spin.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            spin.setToolTip("按权重 BR 筛选，逐档调整，例如 5.0、5.3、5.7、6.0。输入值自动对齐最近一档。")
        self.br_min = self.min_br
        self.br_max = self.max_br
        self.br_min_spin = self.min_br
        self.br_max_spin = self.max_br
        self.minimum_spin = self.min_br
        self.maximum_spin = self.max_br
        br_sep = QLabel("至")
        br_sep.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        br_row.addWidget(self.min_br, 1)
        br_row.addWidget(br_sep)
        br_row.addWidget(self.max_br, 1)
        root.addLayout(br_row)
        self.min_br.valueChanged.connect(self._on_br_min_changed)
        self.max_br.valueChanged.connect(self._on_br_max_changed)

        # 4. 重置筛选
        self.reset_button = QPushButton("重置筛选")
        self.reset_button.setFixedHeight(24)
        self.reset_button.setStyleSheet("QPushButton { padding: 2px 6px; font-size: 12px; }")
        self.reset_button.setToolTip("恢复全部筛选条件为默认")
        self.reset_button.clicked.connect(self._reset_filters)
        self.reset_filters_button = self.reset_button
        root.addWidget(self.reset_button)

        # 5. 五类载具多选按钮
        type_row = QHBoxLayout()
        type_row.setContentsMargins(0, 0, 0, 0)
        type_row.setSpacing(2)
        self.type_buttons: dict[int, QPushButton] = {}
        for type_index, label in enumerate(_TYPE_LABELS):
            button = QPushButton(label)
            button.setCheckable(True)
            button.setFixedHeight(24)
            button.setMinimumWidth(0)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet("QPushButton { padding: 2px 0px; font-size: 12px; }")
            button.setToolTip(f"按载具类型筛选：{label}")
            button.toggled.connect(
                lambda checked, type_idx=type_index: self._on_type_toggled(type_idx, checked)
            )
            self.type_buttons[type_index] = button
            type_row.addWidget(button, 1)
        root.addLayout(type_row)

        # 6. 具体载具搜索 + 下拉
        vehicle_row = QHBoxLayout()
        vehicle_row.setContentsMargins(0, 0, 0, 0)
        vehicle_row.setSpacing(3)
        self.query_edit = QLineEdit()
        self.query_edit.setObjectName("replayVehicleSearch")
        self.query_edit.setPlaceholderText("搜索载具…")
        self.query_edit.setClearButtonEnabled(True)
        self.query_edit.setMinimumWidth(0)
        self.query_edit.setMaximumWidth(118)
        self.query_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.vehicle_search = self.query_edit
        self.search_edit = self.query_edit
        self.vehicle_combo = QComboBox()
        self.vehicle_combo.setObjectName("replayVehicleCombo")
        self.vehicle_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.vehicle_combo.setMinimumContentsLength(4)
        self.vehicle_combo.setMinimumWidth(0)
        self.vehicle_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.vehicle_combo.addItem("全部载具", "")
        self.combo = self.vehicle_combo
        vehicle_row.addWidget(self.query_edit, 1)
        vehicle_row.addWidget(self.vehicle_combo, 1)
        root.addLayout(vehicle_row)
        self.query_edit.textChanged.connect(self._on_query_changed)
        self.vehicle_combo.currentIndexChanged.connect(self._on_vehicle_combo_changed)

        # 7. 红圆击杀 / 蓝方阵亡图层开关（带数字）
        layer_row = QHBoxLayout()
        layer_row.setContentsMargins(0, 0, 0, 0)
        layer_row.setSpacing(6)
        self.kills_check = QCheckBox("击杀 0")
        self.kills_check.setObjectName("replayKillLayer")
        self.kills_check.setIcon(_shape_icon("circle", "#ff403d"))
        self.kills_check.setIconSize(QSize(11, 11))
        self.kills_check.setToolTip("红圆：击杀位置")
        self.deaths_check = QCheckBox("阵亡 0")
        self.deaths_check.setObjectName("replayDeathLayer")
        self.deaths_check.setIcon(_shape_icon("square", "#3896ff"))
        self.deaths_check.setIconSize(QSize(11, 11))
        self.deaths_check.setToolTip("蓝方：阵亡位置")
        self.kill_layer = self.kill_layer_check = self.kills_check
        self.death_layer = self.death_layer_check = self.deaths_check
        self.kills_toggle = self.kills_check
        self.deaths_toggle = self.deaths_check
        for checkbox in (self.kills_check, self.deaths_check):
            checkbox.setChecked(True)
            checkbox.setStyleSheet("QCheckBox { font-size: 12px; spacing: 4px; }")
            layer_row.addWidget(checkbox)
        layer_row.addStretch(1)
        root.addLayout(layer_row)
        self.kills_check.toggled.connect(
            lambda checked: self._on_layer_toggled("kills", checked)
        )
        self.deaths_check.toggled.connect(
            lambda checked: self._on_layer_toggled("deaths", checked)
        )

        # 8. 击杀目标 / 阵亡来源二选一（框选后显示在面板顶部第一行）
        def _mode_button_style(checked_bg: str, checked_border: str) -> str:
            return (
                "QPushButton {"
                f" background-color:{theme.BG}; color:{theme.TEXT};"
                f" border:1px solid {theme.BORDER}; border-radius:3px;"
                " padding:0px 4px; font-size:13px;"
                "}"
                f"QPushButton:hover {{ border:1px solid {theme.ACCENT}; }}"
                "QPushButton:checked {"
                f" background-color:{checked_bg}; color:#ffffff;"
                f" border:1px solid {checked_border}; font-weight:bold;"
                "}"
            )

        mode_row = QHBoxLayout()
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(4)
        self.kill_mode_radio = QPushButton("击杀目标")
        self.kill_mode_radio.setCheckable(True)
        self.kill_mode_radio.setAutoDefault(False)
        self.kill_mode_radio.setFixedHeight(34)
        self.kill_mode_radio.setMinimumWidth(0)
        self.kill_mode_radio.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.kill_mode_radio.setStyleSheet(_mode_button_style("#8b1a1a", "#c0392b"))
        self.kill_mode_radio.setVisible(False)
        self.death_mode_radio = QPushButton("阵亡来源")
        self.death_mode_radio.setCheckable(True)
        self.death_mode_radio.setAutoDefault(False)
        self.death_mode_radio.setFixedHeight(34)
        self.death_mode_radio.setMinimumWidth(0)
        self.death_mode_radio.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.death_mode_radio.setStyleSheet(_mode_button_style("#163b6d", "#2f6fb8"))
        self.death_mode_radio.setChecked(True)
        self.death_mode_radio.setVisible(False)
        self.mode_kill_radio = self.kill_mode_radio
        self.mode_death_radio = self.death_mode_radio
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.kill_mode_radio)
        self.mode_group.addButton(self.death_mode_radio)
        self.kill_mode_radio.toggled.connect(
            lambda checked: self._on_mode_toggled("kill", checked)
        )
        self.death_mode_radio.toggled.connect(
            lambda checked: self._on_mode_toggled("death", checked)
        )
        mode_row.addWidget(self.kill_mode_radio, 1)
        mode_row.addWidget(self.death_mode_radio, 1)

        # 9. 区域统计 / 红蓝图例 / 清除框选（紧贴模式下方，清除框选单独靠右）
        area_row = QHBoxLayout()
        area_row.setContentsMargins(0, 0, 0, 0)
        area_row.setSpacing(3)
        self.area_stats_label = QLabel("区域统计：击杀 0 · 阵亡 0")
        self.area_stats_label.setWordWrap(True)
        self.area_stats_label.setStyleSheet(f"color:{theme.TEXT}; font-size:11px;")
        self.area_stats = self.area_stats_label
        self.area_label = self.area_stats_label
        self.box_hint = QLabel("未框选：请在地图上拖框选择区域")
        self.box_hint.setWordWrap(True)
        self.box_hint.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        self.box_hint_label = self.box_hint
        self.clear_box_button = QPushButton("清除框选")
        self.clear_box_button.setFixedHeight(22)
        self.clear_box_button.setStyleSheet("QPushButton { padding: 1px 4px; font-size: 11px; }")
        self.clear_box_button.setToolTip("清除地图上选定的矩形区域")
        self.clear_box_button.clicked.connect(self._on_clear_box_clicked)
        self.clear_box_button.setVisible(False)
        self.clear_button = self.clear_box_button
        self.clear_btn = self.clear_box_button
        area_row.addWidget(self.area_stats_label, 1)
        area_row.addWidget(self.box_hint, 1)
        area_row.addWidget(self.clear_box_button)
        root.insertLayout(0, mode_row)
        root.insertLayout(1, area_row)

        # 10. 对手前三
        self.ranking_label = QLabel(_format_ranking([]))
        self.ranking_label.setWordWrap(True)
        self.ranking_label.setTextFormat(Qt.TextFormat.PlainText)
        self.ranking_label.setStyleSheet(f"color:{theme.TEXT}; font-size:11px;")
        self.top3_label = self.ranking_label
        root.addWidget(self.ranking_label)

        # 11. 匹配场次与未知侧
        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(4)
        self.match_label = QLabel("匹配场次：0 / 0")
        self.match_label.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        self.match_stats_label = self.match_label
        self.games_label = self.match_label
        self.unknown_label = QLabel("未知侧：0 场")
        self.unknown_label.setStyleSheet(f"color:{theme.DIM}; font-size:11px;")
        self.unknown_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.unknown_side_label = self.unknown_label
        bottom_row.addWidget(self.match_label)
        bottom_row.addStretch(1)
        bottom_row.addWidget(self.unknown_label)
        root.addLayout(bottom_row)

        self._sync_time_labels()
        self._sync_area_text()

    # ------------------------------------------------------------------ public API
    def set_data(self, events, vehicles, sides) -> None:
        """重设面板选项，整批更新期间只发一次 changed。"""
        event_list = list(events or [])
        vehicle_map = dict(vehicles or {})
        side_names = list(sides or [])

        max_ms = 0.0
        brs: list[float] = []
        vehicle_brs: dict[str, list[float]] = {}
        for event in event_list:
            if event is None:
                continue
            ms = self._finite_float(self._event_at(event, 1))
            if ms is not None and ms > max_ms:
                max_ms = ms
            killer_id = self._event_id(event, 7)
            victim_id = self._event_id(event, 8)
            killer_br = self._finite_float(self._event_at(event, 9))
            victim_br = self._finite_float(self._event_at(event, 10))
            if killer_br is not None:
                brs.append(killer_br)
                if killer_id:
                    vehicle_brs.setdefault(killer_id, []).append(killer_br)
            if victim_br is not None:
                brs.append(victim_br)
                if victim_id:
                    vehicle_brs.setdefault(victim_id, []).append(victim_br)

        max_sec = max(0, int(math.ceil(max_ms / 1000.0))) if max_ms > 0 else 0
        if brs:
            base_min = math.floor(min(brs) * 100.0 + 1e-9) / 100.0
            base_max = math.ceil(max(brs) * 100.0 - 1e-9) / 100.0
        else:
            base_min = base_max = 0.0
        lower, upper = base_min, base_max

        with self._quiet():
            self._max = max_sec
            self._side = 0
            self._lo = 0
            self._hi = max_sec
            self._base_min = base_min
            self._base_max = base_max
            self._minimum = base_min
            self._maximum = base_max
            self._types.clear()
            self._vehicle = ""
            self._query = ""
            self._kills = True
            self._deaths = True
            self._mode = "death"
            self._vehicles = {key: info for key, info in vehicle_map.items() if key in vehicle_brs}
            self._vehicle_brs = vehicle_brs

            for index in range(1, 5):
                self.side_buttons[index].setVisible(index <= len(side_names))
                if len(side_names) >= index and side_names[index - 1] not in (None, ""):
                    text = str(side_names[index - 1])
                else:
                    text = f"侧{index}"
                self.side_buttons[index].setText(text)
            self.side_buttons[0].setText("全部" if len(side_names)>2 else "双方")
            for index in range(1, 5):
                self.side_buttons[index].setChecked(False)
            self.side_buttons[0].setChecked(True)

            self.time_slider.setMaximum(self._max)
            self.time_slider.setValues(self._lo, self._hi)

            for spin in (self.min_br, self.max_br):
                spin.setRange(lower, upper)
            self.min_br.setValue(self._minimum)
            self.max_br.setValue(self._maximum)

            for button in self.type_buttons.values():
                button.setChecked(False)

            self.query_edit.setText("")
            self._rebuild_vehicle_combo()

            self.kills_check.setChecked(True)
            self.deaths_check.setChecked(True)
            self.kill_mode_radio.setChecked(False)
            self.death_mode_radio.setChecked(True)

            self._sync_time_labels()
            self._sync_area_text()

        self._emit_changed()

    def filters(self) -> dict[str, Any]:
        return {
            "side": int(self._side),
            "lo": int(self._lo),
            "hi": int(self._hi),
            "minimum": float(self._minimum),
            "maximum": float(self._maximum),
            "types": set(self._types),
            "vehicle": str(self._vehicle or ""),
            "query": str(self._query or ""),
            "kills": bool(self._kills),
            "deaths": bool(self._deaths),
            "mode": "kill" if self._mode == "kill" else "death",
        }

    def set_result(
        self,
        kills: int,
        deaths: int,
        games: int,
        total: int,
        unknown: int,
        boxed: bool,
        ranking,
    ) -> None:
        """更新统计显示。本方法绝不触发 changed。"""
        self._kills_count = self._to_int(kills)
        self._deaths_count = self._to_int(deaths)
        self._games = self._to_int(games)
        self._total = self._to_int(total)
        self._unknown = self._to_int(unknown)
        self._boxed = bool(boxed)

        parsed_ranking: list[tuple[str, int]] = []
        try:
            for item in list(ranking or [])[:3]:
                try:
                    name, count = item
                except (TypeError, ValueError):
                    continue
                parsed_ranking.append((str(name), self._to_int(count)))
        except TypeError:
            parsed_ranking = []
        self._ranking = parsed_ranking

        with QSignalBlocker(self.kills_check), QSignalBlocker(self.deaths_check):
            self.kills_check.setText(f"击杀 {self._kills_count}")
            self.deaths_check.setText(f"阵亡 {self._deaths_count}")
        for control in (self.kill_mode_radio, self.death_mode_radio, self.clear_box_button, self.ranking_label):
            control.setVisible(self._boxed)

        self.match_label.setText(f"匹配场次：{self._games} / {self._total}")
        self.unknown_label.setText(f"未知侧：{self._unknown} 场")
        heading = '击杀目标' if self._mode == 'kill' else '阵亡来源'
        self.ranking_label.setText(_format_ranking(self._ranking).replace('对手前三', heading + ' · 载具前三'))
        self._sync_area_text()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _finite_float(value) -> Optional[float]:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) else None

    @staticmethod
    def _to_int(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _event_at(event, index: int):
        try:
            return event[index]
        except (IndexError, KeyError, TypeError):
            return None

    @classmethod
    def _event_id(cls, event, index: int) -> str:
        value = cls._event_at(event, index)
        return "" if value is None else str(value)

    def _event_widgets(self) -> list[QWidget]:
        return [
            *self.side_buttons.values(),
            self.time_slider,
            self.min_br,
            self.max_br,
            *self.type_buttons.values(),
            self.query_edit,
            self.vehicle_combo,
            self.kills_check,
            self.deaths_check,
            self.kill_mode_radio,
            self.death_mode_radio,
        ]

    @contextmanager
    def _quiet(self):
        self._suppress_changed += 1
        blockers = [QSignalBlocker(widget) for widget in self._event_widgets()]
        try:
            yield
        finally:
            del blockers
            self._suppress_changed -= 1

    def _emit_changed(self) -> None:
        if self._suppress_changed:
            return
        self.changed.emit()

    def _sync_time_labels(self) -> None:
        self.lo_label.setText(_fmt_mmss(self._lo))
        self.hi_label.setText(_fmt_mmss(self._hi))
        self.duration_label.setText("时长 " + _fmt_mmss(max(0, self._hi - self._lo)))

    def set_heatmap_view(self, enabled: bool) -> None:
        self._heatmap_view = enabled
        self._sync_area_text()

    def _sync_area_text(self) -> None:
        title = "本地回放" if self._heatmap_view else "区域统计"
        text = f"{title}　击杀 {self._kills_count}　阵亡 {self._deaths_count}"
        text += ("<br><span style='color:#ff403d'>● 击杀方</span>　─　"
                 "<span style='color:#3896ff'>■ 阵亡方</span>")
        self.kills_check.setVisible(not self._boxed and not self._heatmap_view)
        self.deaths_check.setVisible(not self._boxed and not self._heatmap_view)
        self.match_label.setVisible(self._boxed or not self._heatmap_view)
        self.unknown_label.setVisible(self._boxed or not self._heatmap_view)
        self.area_stats_label.setText(text)
        self.area_stats_label.setVisible(self._boxed)
        self.box_hint.setVisible(not self._boxed)

    # ------------------------------------------------------------------ vehicle list
    @staticmethod
    def _vehicle_fields(info) -> tuple[str, int, str]:
        cn = ""
        en = ""
        type_index = -1
        try:
            cn = "" if info[0] is None else str(info[0])
        except (IndexError, KeyError, TypeError):
            pass
        try:
            type_index = int(info[1])
        except (IndexError, KeyError, TypeError, ValueError):
            type_index = -1
        try:
            en = "" if info[2] is None else str(info[2])
        except (IndexError, KeyError, TypeError):
            pass
        return cn, type_index, en

    def _vehicle_matches(self, vid: str, info) -> bool:
        cn, type_index, en = self._vehicle_fields(info)
        if self._types and type_index not in self._types:
            return False
        query = self._query.strip().casefold()
        if query:
            fields = (cn, en, str(vid))
            if not any(query in field.casefold() for field in fields if field):
                return False
        brs = self._vehicle_brs.get(vid)
        if brs:
            low = float(self._minimum)
            high = float(self._maximum)
            if not any(low - 1e-9 <= br <= high + 1e-9 for br in brs):
                return False
        return True

    def _vehicle_display(self, vid: str, info) -> tuple[str, str]:
        cn, type_index, en = self._vehicle_fields(info)
        label = cn or en or str(vid)
        parts: list[str] = []
        if cn:
            parts.append(cn)
        if en and en != cn:
            parts.append(en)
        if 0 <= type_index < len(_TYPE_LABELS):
            parts.append(_TYPE_LABELS[type_index])
        brs = self._vehicle_brs.get(vid) or []
        if brs:
            br_text = "/".join(f"{br:g}" for br in sorted(set(brs)))
            parts.append(f"BR {br_text}")
        tooltip = " · ".join(parts)
        return label, tooltip

    def _rebuild_vehicle_combo(self) -> None:
        previous = self._vehicle
        current_index = 0
        with QSignalBlocker(self.vehicle_combo):
            self.vehicle_combo.clear()
            self.vehicle_combo.addItem("全部载具", "")
            for vid, info in self._vehicles.items():
                vid_text = str(vid)
                if not self._vehicle_matches(vid_text, info):
                    continue
                label, tooltip = self._vehicle_display(vid_text, info)
                self.vehicle_combo.addItem(label, vid_text)
                index = self.vehicle_combo.count() - 1
                if tooltip:
                    self.vehicle_combo.setItemData(
                        index, tooltip, Qt.ItemDataRole.ToolTipRole
                    )
                if vid_text == previous:
                    current_index = index
            if previous and current_index == 0:
                self._vehicle = ""
            self.vehicle_combo.setCurrentIndex(current_index)

    # ------------------------------------------------------------------ handlers
    def _on_side_toggled(self, side: int, checked: bool) -> None:
        if not checked or self._side == side:
            return
        self._side = side
        self._emit_changed()

    def _on_time_range_changed(self, lo: int, hi: int) -> None:
        lo = int(lo)
        hi = int(hi)
        if lo == self._lo and hi == self._hi:
            self._sync_time_labels()
            return
        self._lo = lo
        self._hi = hi
        self._sync_time_labels()
        self._emit_changed()

    def _on_global_clicked(self) -> None:
        if self._max <= 0:
            return
        self.time_slider.setValues(0, self._max)

    def _on_br_min_changed(self, value: float) -> None:
        new_min = float(value)
        new_max = float(self.max_br.value())
        if new_min > new_max:
            new_min = new_max
            with QSignalBlocker(self.min_br):
                self.min_br.setValue(new_min)
        if new_min == self._minimum and new_max == self._maximum:
            return
        self._minimum = new_min
        self._maximum = new_max
        self._rebuild_vehicle_combo()
        self._emit_changed()

    def _on_br_max_changed(self, value: float) -> None:
        new_max = float(value)
        new_min = float(self.min_br.value())
        if new_max < new_min:
            new_max = new_min
            with QSignalBlocker(self.max_br):
                self.max_br.setValue(new_max)
        if new_min == self._minimum and new_max == self._maximum:
            return
        self._minimum = new_min
        self._maximum = new_max
        self._rebuild_vehicle_combo()
        self._emit_changed()

    def _on_type_toggled(self, type_index: int, checked: bool) -> None:
        changed = False
        if checked:
            if type_index not in self._types:
                self._types.add(type_index)
                changed = True
        else:
            if type_index in self._types:
                self._types.discard(type_index)
                changed = True
        if not changed:
            return
        self._rebuild_vehicle_combo()
        self._emit_changed()

    def _on_query_changed(self, text: str) -> None:
        self._vehicle = ""
        self._query = text or ""
        self._rebuild_vehicle_combo()
        self._emit_changed()

    def _on_vehicle_combo_changed(self, index: int) -> None:
        data = self.vehicle_combo.itemData(index)
        new_vehicle = "" if data is None else str(data)
        if new_vehicle == self._vehicle:
            return
        self._vehicle = new_vehicle
        self._emit_changed()

    def _on_layer_toggled(self, which: str, checked: bool) -> None:
        value = bool(checked)
        if which == "kills":
            if self._kills == value:
                return
            self._kills = value
        else:
            if self._deaths == value:
                return
            self._deaths = value
        self._emit_changed()

    def _on_mode_toggled(self, mode: str, checked: bool) -> None:
        if not checked or self._mode == mode:
            return
        self._mode = mode
        self._sync_area_text()
        self._emit_changed()

    def _on_clear_box_clicked(self) -> None:
        self.clear_requested.emit()

    def _reset_filters(self) -> None:
        before = self.filters()
        with self._quiet():
            self._side = 0
            for side_index, button in self.side_buttons.items():
                button.setChecked(side_index == 0)
            self._lo = 0
            self._hi = self._max
            self.time_slider.setValues(self._lo, self._hi)
            self._minimum = self._base_min
            self._maximum = self._base_max
            self.min_br.setValue(self._minimum)
            self.max_br.setValue(self._maximum)
            self._types.clear()
            for button in self.type_buttons.values():
                button.setChecked(False)
            self._query = ""
            self.query_edit.setText("")
            self._vehicle = ""
            self._rebuild_vehicle_combo()
            self._kills = True
            self._deaths = True
            self.kills_check.setChecked(True)
            self.deaths_check.setChecked(True)
            self._mode = "death"
            self.kill_mode_radio.setChecked(False)
            self.death_mode_radio.setChecked(True)
            self._sync_time_labels()
            self._sync_area_text()
        if self.filters() != before:
            self._emit_changed()
