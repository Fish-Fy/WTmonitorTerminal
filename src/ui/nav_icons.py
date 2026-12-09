"""侧栏入口的手绘线性图标：直接用矢量路径绘制，随 DPI 缩放。"""
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QPushButton, QSizePolicy

from . import theme


class NavButton(QPushButton):
    def __init__(self, symbol: str, label: str, parent=None):
        super().__init__(parent)
        self.symbol = symbol
        self.indicator = False
        self.setProperty("sidebarNav", True)
        self.setCheckable(True)
        self.setFixedHeight(40)
        self.setMinimumWidth(38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_label(label)

    def sizeHint(self):
        return QSize(46, 40)

    def set_label(self, label):
        self.setAccessibleName(label)
        self.setToolTip(label)

    def set_indicator(self, on):
        if self.indicator != bool(on):
            self.indicator = bool(on)
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = theme.DIM if not self.isEnabled() else theme.ACCENT if self.isChecked() else theme.TEXT
        p.setPen(QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.translate(self.width() / 2 - 12, self.height() / 2 - 12)
        if self.symbol == "panels":
            p.drawRoundedRect(QRectF(3, 3, 18, 18), 2, 2)
            p.drawLine(14, 3, 14, 21)
            p.drawLine(14, 9, 21, 9)
            p.drawLine(14, 15, 21, 15)
        elif self.symbol == "map":
            p.drawPolyline(QPolygonF([QPointF(3, 5), QPointF(9, 3), QPointF(15, 6),
                                      QPointF(21, 3), QPointF(21, 19), QPointF(15, 22),
                                      QPointF(9, 19), QPointF(3, 21), QPointF(3, 5)]))
            p.drawLine(9, 3, 9, 19)
            p.drawLine(15, 6, 15, 22)
        elif self.symbol == "vehicle":
            p.drawEllipse(QRectF(3, 3, 18, 18))
            p.drawLine(6, 8, 8, 9)
            p.drawLine(12, 5, 12, 7)
            p.drawLine(18, 8, 16, 9)
            p.drawLine(12, 13, 16, 9)
            p.drawEllipse(QRectF(11, 12, 2, 2))
            p.drawLine(8, 17, 16, 17)
        elif self.symbol == "library":
            p.drawRoundedRect(QRectF(3, 3, 16, 15), 2, 2)
            p.drawPolyline(QPolygonF([QPointF(7, 21), QPointF(22, 21), QPointF(22, 7)]))
            p.drawPolyline(QPolygonF([QPointF(5, 15), QPointF(9, 10), QPointF(12, 13),
                                      QPointF(15, 9), QPointF(17, 12)]))
            p.drawEllipse(QRectF(6, 6, 2, 2))
        elif self.symbol == "phone":
            p.drawRoundedRect(QRectF(6, 2, 12, 20), 2, 2)
            p.drawLine(10, 5, 14, 5)
            p.drawLine(11, 19, 13, 19)
        elif self.symbol == "back":
            p.drawLine(5, 12, 20, 12)
            p.drawPolyline(QPolygonF([QPointF(11, 6), QPointF(5, 12), QPointF(11, 18)]))
        elif self.symbol == "like":
            p.drawRoundedRect(QRectF(3, 10, 4, 10), 1, 1)
            thumb = QPainterPath(QPointF(7, 11))
            thumb.lineTo(11, 5)
            thumb.cubicTo(13, 2, 16, 4, 15, 7)
            thumb.lineTo(14, 10)
            thumb.lineTo(19, 10)
            thumb.quadTo(21, 10, 21, 12)
            thumb.lineTo(20, 18)
            thumb.quadTo(19.5, 20, 17.5, 20)
            thumb.lineTo(9, 20)
            thumb.lineTo(7, 19)
            p.drawPath(thumb)
        if self.indicator:
            p.setPen(QPen(QColor(theme.PANEL), 1.5))
            p.setBrush(QColor(theme.OK))
            p.drawEllipse(QRectF(18, 1, 6, 6))
        p.end()


class RefreshButton(QPushButton):
    """刷新/重连小按钮：断开连接时点亮提示，重连过程中图标自转。"""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self._angle = 0.0
        self._busy = False
        self._hot = False
        self.setProperty("sidebarNav", True)
        self.setProperty("refreshHot", False)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.set_label(label)
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

    def set_label(self, label: str) -> None:
        self.setAccessibleName(label)
        self.setToolTip(label)

    def set_hot(self, hot: bool) -> None:
        """离线时点亮：告诉用户这里能重连。"""
        hot = bool(hot)
        if hot == self._hot:
            return
        self._hot = hot
        self.setProperty("refreshHot", hot)
        self._repolish()

    def set_busy(self, busy: bool) -> None:
        busy = bool(busy)
        if busy == self._busy:
            return
        self._busy = busy
        self.setProperty("refreshBusy", busy)
        self.setEnabled(not busy)          # 重连途中忽略重复点击(图标仍按 ACCENT 画)
        if busy:
            self._timer.start()
        else:
            self._timer.stop()
            self._angle = 0.0
        self._repolish()

    def _repolish(self) -> None:
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def is_busy(self) -> bool:
        return self._busy

    def _tick(self) -> None:
        self._angle = (self._angle + 24.0) % 360.0
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._busy or self._hot:
            color = theme.ACCENT
        elif not self.isEnabled():
            color = theme.DIM
        else:
            color = theme.TEXT
        p.setPen(QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.translate(self.width() / 2.0, self.height() / 2.0)
        p.rotate(self._angle)
        radius = 6.5
        # 缺口留在右上角: 从 340° 顺时针画 280° 到 60°
        p.drawArc(QRectF(-radius, -radius, radius * 2, radius * 2), 340 * 16, -280 * 16)
        # 顺时针方向的箭头
        theta = math.radians(60.0)
        cx, cy = radius * math.cos(theta), -radius * math.sin(theta)
        tx, ty = math.sin(theta), math.cos(theta)
        rx, ry = math.cos(theta), -math.sin(theta)
        head = QPolygonF([
            QPointF(cx + 4.0 * tx, cy + 4.0 * ty),
            QPointF(cx - 0.6 * tx + 2.6 * rx, cy - 0.6 * ty + 2.6 * ry),
            QPointF(cx - 0.6 * tx - 2.6 * rx, cy - 0.6 * ty - 2.6 * ry),
        ])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawPolygon(head)
        p.end()
