"""轰炸目标：旋转 45° 的黄色正方形（菱形）标记，下方显示距离。

用于给没有 CCRP 的飞机做人工投弹：在程序里点选地面目标，持续看距离与航向。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QGraphicsItemGroup, QGraphicsPolygonItem

from ..i18n import tr
from .map_label import MarkerLabel


class BombTargetMarker(QGraphicsItemGroup):
    def __init__(self):
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        self.setData(0, "bomb_target")
        radius = 12.0
        diamond = QPolygonF([
            QPointF(0.0, -radius),
            QPointF(radius, 0.0),
            QPointF(0.0, radius),
            QPointF(-radius, 0.0),
            QPointF(0.0, -radius),
        ])
        fill = QGraphicsPolygonItem(diamond)
        fill.setPen(QPen(Qt.PenStyle.NoPen))
        fill.setBrush(QColor(255, 210, 63, 46))
        self.addToGroup(fill)
        for width, color in ((3.6, "#101010"), (1.8, "#ffd23f")):
            edge = QGraphicsPolygonItem(diamond)
            pen = QPen(QColor(color), width)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            edge.setPen(pen)
            edge.setBrush(Qt.BrushStyle.NoBrush)
            self.addToGroup(edge)
        self._label = MarkerLabel()
        self.addToGroup(self._label)
        self._label.place(0.0, 19.0)
        self._time_label = MarkerLabel(11)
        self.addToGroup(self._time_label)
        self._time_label.hide()
        self._time_text = ""

    def boundingRect(self) -> QRectF:
        rect = QRectF(-12.0, -12.0, 24.0, 24.0)
        for label in (self._label, self._time_label):
            if not label.isVisible():
                continue
            width, height = label.size()
            pos = label.pos()
            rect = rect.united(QRectF(pos.x(), pos.y(), width, height))
        return rect

    def set_info(self, text: str, color: str = "#ffd23f", *, above: bool = False) -> None:
        self.prepareGeometryChange()
        self._label.set_text(text, color)
        self._label.place(0.0, -19.0 - self._label.size()[1] if above else 19.0)

    def info_text(self) -> str:
        return self._label.text()

    def set_time(self, text: str) -> None:
        """在主标签下面再堆一行（如「~12.4 s」）；空串则隐藏。"""
        self.prepareGeometryChange()
        self._time_text = text or ""
        if not self._time_text:
            self._time_label.hide()
            self._time_label.setToolTip("")
            return
        self._time_label.set_text(self._time_text, "#ffd23f")
        self._time_label.setToolTip(tr("距投放点还剩几秒（投放倒计时）"))
        _, label_h = self._label.size() if self._label.isVisible() else (0.0, 0.0)
        self._time_label.place(0.0, 19.0 + label_h + 3.0)

    def time_text(self) -> str:
        return self._time_text
