"""Edit one firing direction without modifying the plan until Save."""
import math

from PySide6.QtCore import QPointF, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QKeySequence, QPen, QShortcut
from PySide6.QtWidgets import (QDoubleSpinBox, QFrame, QGraphicsEllipseItem, QGraphicsItem,
                               QGraphicsLineItem, QGridLayout, QLabel, QPushButton, QSpinBox)

from ..i18n import tr
from ..store.sniper_sectors import STEPS, sector, sector_parameters
from .area_editor import AreaEditor
from .area_items import area_path


class SectorEditor(AreaEditor):
    def __init__(self, view, marker, existing):
        super().__init__(view, 'engage', 'sector', existing)
        self.marker = marker
        self.center = (marker.cx, marker.cy)
        self.history = []
        self.draft = None
        self.handle = None
        self.preview.setZValue(44.5)
        self.axis = QGraphicsLineItem(self.preview)
        pen = QPen(QColor('#fff3d2'), 1.5, Qt.DashLine)
        pen.setCosmetic(True)
        self.axis.setPen(pen)
        for index in range(3):
            r = 6 if index == 1 else 5
            dot = QGraphicsEllipseItem(-r, -r, r*2, r*2, self.preview)
            dot.setFlag(QGraphicsItem.ItemIgnoresTransformations)
            dot.setPen(QPen(QColor('#1c2126'), 2))
            dot.setBrush(QColor('#ff9500' if index == 1 else '#ffffff'))
            dot.setAcceptedMouseButtons(Qt.NoButton)
            self.point_items.append(dot)

        self.panel = QFrame(view.viewport())
        self.panel.setObjectName('sectorPanel')
        self.panel.setStyleSheet('#sectorPanel {background: #111a22; border: 1px solid #53606a; border-radius: 7px;}')
        grid = QGridLayout(self.panel)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setSpacing(6)
        self.bearing, self.spread, self.radius = QSpinBox(), QSpinBox(), QDoubleSpinBox()
        self.bearing.setRange(0, 359)
        self.bearing.setWrapping(True)
        self.spread.setRange(5, 180)
        self.radius.setRange(.5, 141.42)
        self.radius.setDecimals(2)
        self.radius.setSingleStep(1.)
        self.bearing.setToolTip(tr('正北 0°，正东 90°，正南 180°，正西 270°'))
        self.radius.setToolTip(tr('半径按地图尺寸的百分比计算，遇到地图边缘自动缩短。'))
        self.fields = (self.bearing, self.spread, self.radius)
        for col, (box, label) in enumerate(zip(self.fields, (tr('方向'), tr('张角'), tr('半径')))):
            box.setSuffix('%' if col == 2 else '°')
            box.setKeyboardTracking(False)
            grid.addWidget(QLabel(label), 0, col)
            grid.addWidget(box, 1, col)
        self.save = QPushButton(tr('保存'))
        self.save.setProperty('primary', True)
        self.save.clicked.connect(self.commit)
        cancel = QPushButton(tr('取消'))
        cancel.clicked.connect(view.cancel_area_edit)
        grid.addWidget(self.save, 0, 3)
        grid.addWidget(cancel, 1, 3)
        self.message = QLabel()
        self.message.setStyleSheet('color: #c7d4dc;')
        grid.addWidget(self.message, 2, 0, 1, 4)
        for key, callback in (('Return', self.commit), ('Enter', self.commit), ('Esc', view.cancel_area_edit)):
            shortcut = QShortcut(QKeySequence(key), self.panel)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(callback)

        if existing:
            angle, width, radius = sector_parameters(existing)
            initial = (round(math.degrees(angle)+90) % 360, round(math.degrees(width)), radius*100)
        else:
            # Point into the map so new fans at its edges have a usable initial radius.
            x, y = self.center
            angle = math.atan2(.5-y, .5-x) if max(abs(x-.5), abs(y-.5)) > .26 else -math.pi/2
            initial = (round(math.degrees(angle)+90) % 360, 60, 18.)
        self._set(initial)
        self.initial = self.previous = self.values()
        for box in self.fields:
            box.valueChanged.connect(self._changed)
        self.panel.show()
        self.place_panel()
        view._hint(tr('拖动橙点调整方向和半径，拖动白点调整张角。Enter 保存，Esc 取消。'))

    def place_panel(self):
        self.panel.adjustSize()
        vp = self.view.viewport()
        x = max(0, (vp.width()-self.panel.width())//2)
        y = 12 if self.center[1] >= .5 else max(0, vp.height()-self.panel.height()-12)
        self.panel.move(x, y)
        self.panel.raise_()

    def close(self):
        self.panel.hide()
        self.panel.deleteLater()
        super().close()

    def values(self):
        return tuple(box.value() for box in self.fields)

    def _set(self, values):
        for box, value in zip(self.fields, values):
            with QSignalBlocker(box):
                box.setValue(value)
        self.redraw()

    def _changed(self):
        self.history.append(self.previous)
        self.previous = self.values()
        self.redraw()

    def undo(self):
        if self.pressed is None and self.history:
            self.previous = self.history.pop()
            self._set(self.previous)

    def press(self, position):
        self.view.setFocus(Qt.MouseFocusReason)
        self.pressed = position
        distances = [(self.view.mapFromScene(dot.scenePos()) - position).manhattanLength()
                     for dot in self.point_items]
        nearest = distances.index(min(distances))
        self.handle = nearest if min(distances) <= 14 and self.draft else 1
        self.move(position)

    def move(self, position):
        if self.pressed is None:
            return
        x, y = self._map_point(position)
        dx, dy = x-self.center[0], y-self.center[1]
        if math.hypot(dx, dy) < .001:
            return
        angle = math.degrees(math.atan2(dy, dx)) + 90
        bearing, spread, radius = self.values()
        if self.handle == 1:
            bearing, radius = round(angle) % 360, 100 * math.hypot(dx, dy)
        else:
            spread = round(abs((angle-bearing+180) % 360 - 180)*2)
        self._set((bearing, spread, radius))

    def release(self, position):
        if self.pressed is None:
            return
        self.move(position)
        self.pressed = None
        if self.values() != self.previous:
            self.history.append(self.previous)
            self.previous = self.values()

    def redraw(self):
        bearing, spread, radius = self.values()
        try:
            self.draft = sector(self.center, math.radians(bearing-90), math.radians(spread),
                                radius/100, self.existing.id if self.existing else None)
        except ValueError:
            self.draft = None
        self.save.setEnabled(self.draft is not None)
        self.preview.setVisible(self.draft is not None)
        if not self.draft:
            self.message.setText(tr('地图边缘空间不足，请调整方向或张角。'))
            return
        w, h = self.view._img_w, self.view._img_h
        origin, *arc = self.draft.geometry
        tip = arc[STEPS//2]
        self.preview.setPath(area_path('polygon', self.draft.geometry, w, h))
        self.axis.setLine(origin[0]*w, origin[1]*h, tip[0]*w, tip[1]*h)
        for dot, (x, y) in zip(self.point_items, (arc[0], tip, arc[-1])):
            dot.setPos(QPointF(x*w, y*h))
        actual = math.dist(origin, tip)*100
        self.message.setText(tr('受地图边缘限制，实际半径 {0}%', round(actual, 2))
                             if actual + .02 < radius else tr('橙点调方向和半径，白点调张角'))

    def commit(self):
        if (self.pressed is not None or self.view._area_editor is not self or
                self.view.current_scheme() is not self.scheme):
            return
        for box in self.fields:
            box.interpretText()
        if not self.draft:
            return
        if self.existing and self.values() == self.initial:
            self.view.cancel_area_edit()
            self.view._hint(tr('狙击扇形未更改'), 2500)
            return
        if self.view._save_area_change(self.existing, self.draft):
            self.view.cancel_area_edit()
            if self.view.current_scheme() is self.scheme:
                self.view.scene().clearSelection()
                self.view._marker_items[self.marker.id].setSelected(True)
            self.view._hint(tr('狙击扇形已保存'), 3000)
        elif self.view._area_editor is self:
            self.view._hint(tr('区域未保存 · Enter 重试{0} · Esc 取消', ''))
