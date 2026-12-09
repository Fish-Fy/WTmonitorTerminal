"""地图标记下面的小字标注：固定像素大小，不随地图缩放变大变小。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsItemGroup, QGraphicsPathItem, QGraphicsSimpleTextItem,
)


class MarkerLabel(QGraphicsItemGroup):
    """深色底 + 亮色字的小标签，挂在标记图元下面。"""

    def __init__(self, pixel_size: int = 12):
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setData(0, "marker_label")
        self._bg = QGraphicsPathItem()
        self._bg.setPen(QPen(Qt.PenStyle.NoPen))
        self._bg.setBrush(QColor(8, 14, 24, 190))
        self._text = QGraphicsSimpleTextItem()
        font = self._text.font()
        font.setPixelSize(int(pixel_size))
        font.setBold(True)
        self._text.setFont(font)
        self.addToGroup(self._bg)
        self.addToGroup(self._text)
        self.hide()

    def boundingRect(self) -> QRectF:
        # 显式给包围盒：QGraphicsItemGroup 的子项改了字号/路径后包围盒不会自己失效,
        # 视图就只重画旧范围, 旧字残留成"双重影"。
        return self._text.boundingRect().adjusted(-4.0, -2.0, 4.0, 2.0)

    def set_text(self, text: str, color: str = "#ffffff") -> None:
        self.prepareGeometryChange()
        text = text or ""
        self._text.setText(text)
        if not text:
            self.hide()
            return
        self._text.setBrush(QColor(color))
        rect = self._text.boundingRect()
        pad_x, pad_y = 4.0, 2.0
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(-pad_x, -pad_y, pad_x, pad_y), 3.0, 3.0)
        self._bg.setPath(path)
        self.show()

    def size(self) -> tuple[float, float]:
        """文字 + 内边距的实际尺寸（group.boundingRect 在首次布局前是空的）。"""
        rect = self._text.boundingRect()
        return rect.width() + 8.0, rect.height() + 4.0

    def text(self) -> str:
        return self._text.text()

    def place(self, cx: float, top: float) -> None:
        """水平中心放在 cx、上沿放在 top（像素坐标，相对父标记）。"""
        self.prepareGeometryChange()
        # 用文字自身的 rect 算中心：QGraphicsItemGroup.boundingRect() 在子项刚加入时可能是空的
        rect = self._text.boundingRect()
        self.setPos(cx - (rect.x() + rect.width() / 2.0), top)
