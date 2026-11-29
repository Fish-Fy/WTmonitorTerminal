"""单行名称超出可用宽度时滚动，两端各停留一秒。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QFrame, QLabel


FRAME_MS = 33
_PIXELS_PER_SECOND = 52
_PAUSE_SECONDS = 1


def scroll_offset(overflow: int, elapsed: float) -> int:
    if overflow <= 0:
        return 0
    travel = overflow / _PIXELS_PER_SECOND
    phase = elapsed % (travel + 2 * _PAUSE_SECONDS)
    return round(min(overflow, max(0, phase - _PAUSE_SECONDS) * _PIXELS_PER_SECOND))


def draw_scrolling_text(painter, area, text: str, width: int, started: float) -> bool:
    if area.isEmpty():
        return False
    overflow = width - area.width()
    offset = scroll_offset(overflow, time.monotonic() - started)
    painter.save()
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    painter.drawText(area.adjusted(-offset, 0, max(0, overflow) - offset, 0),
                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
    painter.restore()
    return overflow > 0


class ScrollingLabel(QLabel):
    def __init__(self, parent=None, *, fixed_prefix: str = ""):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._fixed_prefix = fixed_prefix
        self._started = time.monotonic()
        self._timer = QTimer(self, singleShot=True, interval=FRAME_MS)
        self._timer.timeout.connect(self.update)

    def setText(self, text: str) -> None:
        if text != self.text():
            self._started = time.monotonic()
        super().setText(text)

    def showEvent(self, event) -> None:
        self._started = time.monotonic()
        super().showEvent(event)

    def paintEvent(self, event) -> None:
        area = self.contentsRect().adjusted(self.margin(), 0, -self.margin(), 0)
        text = self.text()
        width = self.fontMetrics().horizontalAdvance(text)
        if area.isEmpty() or width <= area.width():
            super().paintEvent(event)
            return
        QFrame.paintEvent(self, event)
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        if self._fixed_prefix and text.startswith(self._fixed_prefix):
            prefix_width = self.fontMetrics().horizontalAdvance(self._fixed_prefix)
            painter.save()
            painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
            painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._fixed_prefix)
            painter.restore()
            area.setLeft(area.left() + prefix_width)
            text = text[len(self._fixed_prefix):]
            width = self.fontMetrics().horizontalAdvance(text)
        draw_scrolling_text(painter, area, text, width, self._started)
        painter.end()
        if not self._timer.isActive():
            self._timer.start()
