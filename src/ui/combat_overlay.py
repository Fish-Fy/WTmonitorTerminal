"""独立置顶透明窗口，显示交战车型和威胁告警。

为什么是独立窗口而不是地图叠加层: 游戏窗口在最前时, 终端主窗口(连同地图叠加层)根本
看不见。本窗口无边框 / 置顶 / 半透明底 / **点击穿透**, 不抢游戏输入；位置可在“弹窗位置…”
对话框里预览调整，没有保存位置时仍沿用 config.yaml → combat_overlay.x/y 与旧主屏逻辑。

连杀、附近队友阵亡和交战车型共用紧凑卡片，各自显示倒计时。交战记录保留多条。
"""
from __future__ import annotations

import copy
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QProgressBar, QVBoxLayout, QWidget,
)

from ..agent.events import FeedItem, display_verb
from ..agent.overlay_position import (
    available_rect, current_position_details, normalize_overlay_position,
    resolve_overlay_position,
)
from ..agent.threatwatch import NearbyDeathNotice, RampageNotice
from ..i18n import tr
from .overlay_screen_watcher import OverlayScreenWatcher
from .scrolling_text import ScrollingLabel


def _screen_snapshot() -> tuple[list, object | None]:
    """集中取屏幕快照，便于测试替换与避免各功能各自维护屏幕列表。"""
    return list(QApplication.screens()), QApplication.primaryScreen()

_STREAK_AMBER = "#f2c578"
_NEARBY_ORANGE = "#ff9b76"
_DAMAGE_DEALT_GREEN = "#76dfba"
_DAMAGE_TAKEN_RED = "#ff89a4"


class CombatCard(QFrame):
    """Compact timed card shared by the combat overlay and in-window notices."""

    def __init__(self, parent: QWidget, *, scrolling: bool = True, scale: float = 1.0,
                 value_width: int = 64):
        super().__init__(parent)
        self._value_width = value_width
        self._scale = max(0.5, min(2.0, float(scale)))
        self._contents: dict | None = None
        self._bilingual: dict | None = None
        self.setObjectName("combatCard")
        self._apply_frame_style()
        self.summary = ""
        self._duration = 0.0
        self._expires_at = 0.0
        self._layout = layout = QVBoxLayout(self)
        self._row = row = QHBoxLayout()
        layout.addLayout(row)

        self._accent = QFrame(self)
        row.addWidget(self._accent)
        self._info = info = QVBoxLayout()
        row.addLayout(info)
        self.title = self._label(13, _STREAK_AMBER, bold=True)
        self.primary = self._label(15, "#f5f6f7", bold=True, scrolling=scrolling)
        self.secondary = self._label(12, "#afbdc7", scrolling=scrolling)
        self.detail = self._label(11, "#d1b481")
        for label in (self.title, self.primary, self.secondary, self.detail):
            info.addWidget(label)

        self.value = self._label(36, _STREAK_AMBER, bold=True)
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.value)

        self.progress = QProgressBar(self)
        self.progress.setAccessibleName(tr("提示剩余时间"))
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self._apply_layout_metrics()

    def _px(self, base: float) -> int:
        return max(1, int(round(base * self._scale)))

    def _apply_frame_style(self) -> None:
        radius = self._px(7)
        self.setStyleSheet("QFrame#combatCard { background: rgba(22, 33, 40, 246); "
                           f"border: 1px solid #42535d; border-radius: {radius}px; }}")

    def _apply_layout_metrics(self) -> None:
        self._layout.setContentsMargins(self._px(9), self._px(7), self._px(9), self._px(7))
        self._layout.setSpacing(self._px(5))
        self._row.setSpacing(self._px(7))
        self._info.setSpacing(self._px(1))
        self._accent.setFixedWidth(self._px(3))
        self.progress.setFixedHeight(self._px(3))

    def _label(self, size: int, color: str, *, bold: bool = False, scrolling: bool = False) -> QLabel:
        label = ScrollingLabel(self) if scrolling else QLabel(self)
        label.setTextFormat(Qt.PlainText)
        self._style_label(label, self._px(size), color, bold=bold)
        return label

    @staticmethod
    def _style_label(label: QLabel, size: int, color: str, *, bold: bool) -> None:
        weight = "bold" if bold else "normal"
        label.setStyleSheet(f"color: {color}; background: transparent; "
                            f"font-size: {size}px; font-weight: {weight};")
        label.ensurePolished()

    def _style_base_labels(self, title_color: str = _STREAK_AMBER) -> None:
        self._style_label(self.title, self._px(13), title_color, bold=True)
        self._style_label(self.primary, self._px(15), "#f5f6f7", bold=True)
        self._style_label(self.secondary, self._px(12), "#afbdc7", bold=False)
        self._style_label(self.detail, self._px(11), "#d1b481", bold=False)
        self._style_label(self.value, self._px(36), _STREAK_AMBER, bold=True)

    def _accent_style(self, color: str) -> str:
        radius = self._px(1)
        return f"background: {color}; border-radius: {radius}px;"

    def _progress_style(self, color: str) -> str:
        radius = self._px(1)
        return (f"QProgressBar {{ border: none; border-radius: {radius}px; background: #32414b; }}"
                f" QProgressBar::chunk {{ background: {color}; border-radius: {radius}px; }}")

    def _apply_contents(self, *, keep_visibility: bool = False) -> None:
        state = self._contents
        if state is None:
            return
        color = state["color"]
        self._accent.setStyleSheet(self._accent_style(color))
        self._style_base_labels(color)
        self.progress.setStyleSheet(self._progress_style(color))
        fields = ((self.title, state["title"]), (self.primary, state["primary"]),
                  (self.secondary, state["secondary"]), (self.detail, state["detail"]))
        text_width = min(self._px(152),
                         max(label.fontMetrics().horizontalAdvance(text) for label, text in fields))
        for label, text in fields:
            label.setFixedWidth(text_width)
            label.setText(text if isinstance(label, ScrollingLabel)
                          else label.fontMetrics().elidedText(text, Qt.ElideRight, text_width))
            if not keep_visibility:
                label.setVisible(bool(text))

        cue = state["cue"]
        base_size = max(18, 36 - 4 * max(0, len(cue) - 2))
        size = self._px(base_size)
        self._style_label(self.value, size, color, bold=True)
        advance = self.value.fontMetrics().horizontalAdvance(cue)
        value_cap = self._px(self._value_width)
        pad = self._px(2)
        if advance + pad > value_cap and advance > 0:
            size = max(self._px(12), size * (value_cap - pad) // advance)
            self._style_label(self.value, size, color, bold=True)
        self.value.setText(cue)
        value_width = min(value_cap, self.value.fontMetrics().horizontalAdvance(cue) + pad)
        self.value.setFixedWidth(value_width)
        self.setFixedWidth(self._px(9) * 2 + self._px(3) + self._px(7) * 2 + text_width + value_width)

    def set_contents(self, *, title: str, primary: str, cue: str, color: str,
                     secondary: str = "", detail: str = "") -> None:
        self._bilingual = None
        self._contents = {
            "title": title, "primary": primary, "secondary": secondary,
            "detail": detail, "cue": cue, "color": color,
        }
        self._apply_contents()

    def _apply_bilingual(self, *, keep_visibility: bool = False) -> None:
        state = self._bilingual
        if state is None:
            return
        color = "#a9c8ff"
        width = self._px(300)
        self._accent.setStyleSheet(self._accent_style(color))
        self._style_label(self.title, self._px(12), color, bold=True)
        self.title.setText(self.title.fontMetrics().elidedText(state["title"], Qt.ElideRight, width))
        for label, text, base_size, label_color, bold in (
                (self.primary, state["translated"], 15, "#f5f6f7", True),
                (self.secondary, state["original"], 12, "#afbdc7", False)):
            self._style_label(label, self._px(base_size), label_color, bold=bold)
            label.setWordWrap(True)
            label.setFixedWidth(width)
            label.setText(text)
            label.setMinimumHeight(0)
            label.setMaximumHeight(16777215)
            label.setFixedHeight(label.heightForWidth(width))
        if not keep_visibility:
            self.detail.hide()
            self.value.hide()
        self.setFixedWidth(self._px(335))
        self.summary = f"{state['title']}\n{state['translated']}\n{state['original']}"

    def set_bilingual(self, title: str, translated: str, original: str) -> None:
        self._contents = None
        self._bilingual = {"title": title, "translated": translated, "original": original}
        self._apply_bilingual()

    def _set_scale_factor(self, factor: float) -> None:
        self._scale = max(0.5, min(2.0, float(factor)))
        self._apply_frame_style()
        self._apply_layout_metrics()
        if self._bilingual is not None:
            self._apply_bilingual(keep_visibility=True)
        elif self._contents is not None:
            self._apply_contents(keep_visibility=True)
        else:
            self._style_base_labels()
        self.updateGeometry()

    def start(self, now: float, seconds: float) -> None:
        self._duration = float(seconds)
        self._expires_at = now + self._duration
        self.progress.setValue(self.progress.maximum())

    def update_progress(self, now: float) -> bool:
        remaining = self._expires_at - now
        if remaining <= 0:
            return False
        self.progress.setValue(round(self.progress.maximum() * min(1.0, remaining / self._duration)))
        return True


class CombatOverlay(QWidget):
    """只读悬浮窗。clock 可注入(测试用假时钟驱动过期)。"""

    def __init__(self, ttl: float = 8.0, max_rows: int = 6, clock=None, parent=None):
        super().__init__(parent,
                         Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)   # 弹出时不抢焦点(游戏不被切出去)
        self.setObjectName("combatOverlay")
        self.setStyleSheet("QWidget#combatOverlay { background: transparent; }")
        self._ttl = float(ttl)
        self._max_rows = max(1, int(max_rows))
        self._clock = clock or time.monotonic
        self._rows: list[CombatCard] = []
        self._chat_rows: list[CombatCard] = []
        self._active_alert: NearbyDeathNotice | RampageNotice | None = None
        self._legacy_position = (-1, -1)
        self._position_preference: dict | None = None
        self._position: tuple[int, int] | None = None
        self._scale_percent = 100
        self._scale = 1.0
        self.setMinimumSize(0, 0)

        # 逻辑内容容器：不参与外窗布局，超高时由外窗自然裁掉下方
        self._stack = QWidget(self)
        self._stack.setObjectName("combatStack")
        self._stack.setStyleSheet("QWidget#combatStack { background: transparent; }")
        self._stack.move(0, 0)
        self._layout = lay = QVBoxLayout(self._stack)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._alert_card = CombatCard(self._stack, scale=self._scale)
        self._alert_card.hide()
        lay.addWidget(self._alert_card, alignment=Qt.AlignRight)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self._rows_lay)
        self._briefing_card = CombatCard(self._stack, scrolling=False, scale=self._scale)
        self._briefing_card.progress.hide()
        self._briefing_card.hide()
        lay.addWidget(self._briefing_card, alignment=Qt.AlignRight)
        self._chat_lay = QVBoxLayout()
        lay.addLayout(self._chat_lay)
        lay.addStretch(1)
        self._apply_scale_layout()

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.sweep)
        self._timer.start()

        self._screen_watcher = OverlayScreenWatcher(self)
        self._screen_watcher.changed.connect(self._fit_contents)
        self._screen_watcher.start()

    # ------------------------------------------------------------------ 内容
    def add_damage(self, item: FeedItem) -> None:
        event = item.event
        if event is None:
            return
        mine = item.category == "self_action"
        name, vehicle = (event.victim, event.victim_vehicle) if mine else (event.actor, event.actor_vehicle)
        card = CombatCard(self._stack, scale=self._scale)
        title = tr("你{0}" if mine else "你被{0}", display_verb(event.verb)).capitalize()
        card.set_contents(title=title,
                          primary=vehicle or tr("载具不明"), secondary=name or "",
                          cue="→" if mine else "←", color=_DAMAGE_DEALT_GREEN if mine else _DAMAGE_TAKEN_RED)
        card.summary = item.display
        card.start(self._clock(), self._ttl)
        self._rows_lay.addWidget(card, alignment=Qt.AlignRight)
        card.show()
        self._rows.append(card)
        while len(self._rows) > self._max_rows:
            self._drop(self._rows.pop(0))
        self.sweep()
        self._update_timer()
        self._fit_contents()

    def banner(self, notice: NearbyDeathNotice | RampageNotice, seconds: float = 5.0) -> None:
        """顶部告警在 seconds 后自动隐藏。"""
        card = self._alert_card
        if isinstance(notice, RampageNotice):
            card.set_contents(title=tr("连杀嘉奖") if notice.award else tr("连续击杀"),
                              primary=notice.actor, secondary=notice.vehicle_label, detail=notice.award,
                              cue=f"×{notice.count}", color=_STREAK_AMBER)
        else:
            card.set_contents(title=tr("附近队友阵亡"), primary=tr("近 {0:.0f} 秒", notice.window),
                              cue=f"×{notice.count}", color=_NEARBY_ORANGE)
        self._active_alert = notice
        card.start(self._clock(), seconds)
        card.show()
        self._update_timer()
        self._fit_contents()

    # ------------------------------------------------------------------ 清理
    def add_translation(self, message, translated: str) -> None:
        card = CombatCard(self._stack, scrolling=False, scale=self._scale)
        title = message.sender + (f" · {message.channel}" if message.channel else "")
        card.set_bilingual(title, translated, message.text)
        card.progress.setStyleSheet("QProgressBar { border: none; background: #32414b; }"
                                   "QProgressBar::chunk { background: #a9c8ff; }")
        card.start(self._clock(), 12.0)
        self._chat_lay.addWidget(card, alignment=Qt.AlignRight)
        self._chat_rows.append(card)
        while len(self._chat_rows) > 3:
            self._drop(self._chat_rows.pop(0))
        card.show()
        self._update_timer()
        self._fit_contents()

    def show_briefing(self, title: str, translated: str, original: str) -> None:
        self._briefing_card.set_bilingual(title, translated, original)
        self._briefing_card.show()
        self._fit_contents()

    def hide_briefing(self) -> None:
        if not self._briefing_card.isHidden():
            self._briefing_card.hide()
            self._fit_contents()

    def clear_translations(self) -> None:
        for card in self._chat_rows:
            self._drop(card)
        self._chat_rows.clear()
        self._update_timer()
        self._fit_contents()

    def hide_nearby_alert(self) -> None:
        if isinstance(self._active_alert, NearbyDeathNotice):
            self._hide_alert()
            self._update_timer()
            self._fit_contents()

    def _hide_alert(self) -> None:
        self._active_alert = None
        self._alert_card.hide()

    def clear_rows(self) -> None:
        for card in self._rows:
            self._drop(card)
        self._rows.clear()
        self._update_timer()
        self._fit_contents()

    def clear(self) -> None:
        self._hide_alert()
        self.clear_rows()
        self.clear_translations()

    def sweep(self) -> None:
        """清理过期卡片，并更新仍在显示的进度条。"""
        now = self._clock()
        keep = []
        for card in self._rows:
            if card.update_progress(now):
                keep.append(card)
            else:
                self._drop(card)
        rows_expired = len(keep) != len(self._rows)
        self._rows = keep
        chat_keep = []
        for card in self._chat_rows:
            if card.update_progress(now):
                chat_keep.append(card)
            else:
                self._drop(card)
        rows_expired = rows_expired or len(chat_keep) != len(self._chat_rows)
        self._chat_rows = chat_keep
        alert_expired = self._active_alert is not None and not self._alert_card.update_progress(now)
        if alert_expired:
            self._hide_alert()
        if rows_expired or alert_expired:
            self._update_timer()
            self._fit_contents()

    def _update_timer(self) -> None:
        interval = 100 if self._rows or self._chat_rows or self._active_alert is not None else 500
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)

    def _drop(self, card: CombatCard) -> None:
        self._rows_lay.removeWidget(card)
        self._chat_lay.removeWidget(card)
        card.hide()
        card.deleteLater()

    # ------------------------------------------------------------------ 测试/探测接口
    def row_count(self) -> int:
        return len(self._rows)

    def texts(self) -> list[str]:
        return [card.summary for card in self._rows]

    def row_style(self, index: int) -> str:
        return self._rows[index].title.styleSheet()

    def banner_text(self) -> str:
        return self._active_alert.message if self._active_alert is not None else ""

    # ------------------------------------------------------------------ 定位
    def place_default(self, x: int = -1, y: int = -1) -> None:
        """兼容旧调用：设置 config.yaml 的 x/y，再按当前偏好解析位置。"""
        self._legacy_position = (int(x), int(y))
        self._fit_contents()

    def set_position_preference(self, position) -> None:
        """应用（或清除）已保存的 0..1 屏幕比例位置，立即重排。"""
        self._position_preference = normalize_overlay_position(position)
        self._fit_contents()

    def position_preference(self) -> dict | None:
        return copy.deepcopy(self._position_preference)

    def refresh_position(self) -> None:
        self._fit_contents()

    def _apply_scale_layout(self) -> None:
        spacing = max(1, int(round(2 * self._scale)))
        self._layout.setSpacing(spacing)
        self._rows_lay.setSpacing(spacing)
        self._chat_lay.setSpacing(spacing)

    def set_scale(self, percent) -> None:
        """按百分比缩放全部现有及后续卡片，不影响内容、显示状态与倒计时。"""
        try:
            if isinstance(percent, bool):
                raise ValueError
            value = int(round(float(percent)))
        except (TypeError, ValueError, OverflowError):
            value = 100
        value = max(50, min(200, value))
        self._scale_percent = value
        self._scale = value / 100.0
        self._apply_scale_layout()
        cards = [self._alert_card, *self._rows, self._briefing_card, *self._chat_rows]
        for card in cards:
            card._set_scale_factor(self._scale)
        self._fit_contents()

    def _fit_contents(self) -> None:
        self._layout.invalidate()
        hint = self._layout.sizeHint()
        # 给逻辑内容容器足够空间，不压缩卡片；外窗按屏幕限制尺寸时会自然裁掉下方
        self._stack.resize(hint)
        self._layout.activate()
        width, height = hint.width(), hint.height()
        screens, primary = _screen_snapshot()
        details = current_position_details(
            self._position_preference, self._legacy_position[0], self._legacy_position[1],
            (width, height), screens, primary)
        if details is not None:
            rect = available_rect(details.get("screen"))
            if rect is not None:
                width = min(width, rect[2])
                height = min(height, rect[3])
        self.resize(width, height)
        pos = resolve_overlay_position(
            self._position_preference, self._legacy_position[0], self._legacy_position[1],
            (self.width(), self.height()), screens, primary)
        if pos is None:
            return
        self.move(pos[0], pos[1])
        self._position = pos

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._screen_watcher.running:
            self._screen_watcher.start()
            self._fit_contents()

    def closeEvent(self, event) -> None:
        self._screen_watcher.stop()
        super().closeEvent(event)
