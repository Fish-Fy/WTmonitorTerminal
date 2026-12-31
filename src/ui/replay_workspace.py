"""Offline replay controls and viewport interactions for the map library."""
import logging
from zipfile import ZipFile, BadZipFile

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QSignalBlocker, QTimer, QThreadPool, Signal
from PySide6.QtGui import QColor, QPainter, QRegion
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from ..agent import mapimg
from ..agent.replay_analysis import Selection, read_map, read_task, mission_key, replay_path, select
from ..agent.uiprefs import REPLAY_LAYERS
from ..i18n import map_name, tr
from .heatmap_panel import _HeatmapSlider
from .task_filter import mission_name
from .replay_paint import ReplayLayer, draw_selection
from .replay_motion import MotionGeometry
from .replay_panel import ReplayPanel


def _opacity_control(title, minimum):
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    caption = QLabel(title)
    slider = _HeatmapSlider(Qt.Horizontal)
    slider.setRange(minimum, 100)
    slider.setMinimumHeight(24)
    slider.setAccessibleName(title)
    slider.setTracking(False)
    caption.setBuddy(slider)
    value = QLabel()
    value.setMinimumWidth(value.fontMetrics().horizontalAdvance("100%"))
    value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    slider.sliderMoved.connect(lambda percent: value.setText(f"{percent}%"))
    slider.valueChanged.connect(lambda percent: value.setText(f"{percent}%"))
    layout.addWidget(caption)
    layout.addWidget(slider, 1)
    layout.addWidget(value)
    return row, slider, value


def _render_layer(result, key):
    transform, size, dpr, width, height = key

    def point(x, y):
        return transform.map(float(x * width), float(y * height))

    points = [(t, *point(x, y)) for t, x, y in result.points]
    pairs = [(*point(x, y), *point(u, v)) for x, y, u, v in result.pairs]
    return ReplayLayer(size, dpr, points, pairs)


class ReplayWorkspace(QWidget):
    _rendered = Signal(object, object, object)

    def __init__(self, win, editor):
        super().__init__()
        self.win, self.editor, self.view = win, editor, win.map_view
        self.box = self.anchor = self.hover = None
        self.events, self.cars = [], {}
        self.result = Selection()
        self._layer = None
        self._view_key = None
        self._geometry = None
        self._rendering = False
        self._failed_render = None
        self._rendered.connect(self._accept_layer, Qt.QueuedConnection)
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.timeout.connect(self._flush_zoom)
        self._motion = QTimer(self)
        self._motion.setSingleShot(True)
        self._motion.setInterval(160)
        self._motion.timeout.connect(self._settle)
        self.restore_layout = None
        self.task = QComboBox()
        self.task.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.note = QLabel()
        self.note.setProperty('muted', True)
        self.note.setWordWrap(True)
        self.panel = ReplayPanel()
        self._heatmap_view = False
        self.layer_controls = QWidget()
        controls = QVBoxLayout(self.layer_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.layer_group = QButtonGroup(self)
        self.layer_buttons = {}
        for key, label in REPLAY_LAYERS.items():
            button = QPushButton(tr(label))
            button.setCheckable(True)
            button.setProperty("sidebarNav", True)
            button.clicked.connect(lambda checked, mode=key: self._select_layer(mode))
            self.layer_group.addButton(button)
            self.layer_buttons[key] = button
            row.addWidget(button)
        controls.addLayout(row)
        self.opacity_row, self.opacity, self.opacity_label = _opacity_control(tr("热力图透明度"), 1)
        self.opacity.valueChanged.connect(self._set_opacity)
        controls.addWidget(self.opacity_row)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 0, 6, 4)
        layout.addWidget(self.task)
        layout.addWidget(self.layer_controls)
        layout.addWidget(self.note)
        layout.addWidget(self.panel)
        layout.addStretch()
        self.task.activated.connect(self.load)
        self.panel.changed.connect(self.refresh)
        self.panel.clear_requested.connect(self.clear)
        self.hide()

    def _select_layer(self, mode):
        if self.win.ui_prefs.replay_layer != mode:
            self.win.ui_prefs.replay_layer = mode
            self.win._save_ui_prefs()
        self.win._refresh_heatmap()

    def _set_opacity(self, value):
        self.win.ui_prefs.replay_heatmap_opacity = value
        self.win._save_ui_prefs()
        self.win._refresh_heatmap()

    def sync_layers(self, status, visible):
        # Keep the selection and filtered results intact, even while the image decodes.
        mode = self.win.ui_prefs.replay_layer
        self._heatmap_view = mode == "heatmap" and not status
        self.panel.set_heatmap_view(self._heatmap_view)
        self.opacity_row.setVisible(self._heatmap_view)
        self.opacity_label.setText(f"{self.opacity.value()}%")
        if mode == "points":
            note = tr("陆战历史 · 出生侧按开局路线推断，时间轴截至最后一次交战。左键框选，松开后统计，中键平移，悬停突出单条连线。")
        elif status:
            note = tr("{0}，已显示回放点位。", status)
        elif not visible:
            note = tr("正在加载第三方热力图…")
        else:
            note = tr("左键框选显示本地交战点和连线，悬停高亮。清除框选后只看热力图。")
        self.note.setText(note)
        if not self._show_replay:
            self.hover = None
            if self._layer is not None:
                self._layer.hot = -1
        self.view.viewport().update()

    @property
    def _show_replay(self):
        # While dragging, result still belongs to the previous box or the entire map.
        return not self._heatmap_view or (
            self.box is not None and self.anchor is None and bool(self.result.pairs)
        )

    def enter(self):
        self.win._end_edit_if_active()
        self.show()
        self.panel.hide()
        self.layer_controls.hide()
        prefs = self.win.ui_prefs
        self.layer_buttons[prefs.replay_layer].setChecked(True)
        with QSignalBlocker(self.opacity):
            self.opacity.setValue(prefs.replay_heatmap_opacity or prefs.heatmap_opacity or 55)
        self.task.clear()
        self.task.hide()
        self.path = replay_path(self.win.data_root, self.win.resource_root)
        try:
            with ZipFile(self.path) as z:
                self.keys = set(z.namelist())
        except (OSError, BadZipFile):
            self.note.setText('未找到可用的回放数据包')
            return
        scene = self.editor._current()
        if not scene:
            self.note.setText('请先返回地图库选中一张陆战地图。')
            return
        meta = mapimg.read_meta(self.win.data_root, scene)
        level = meta.get('public_level')
        # Some cached tank maps have been classified as air by live telemetry.
        image = str(meta.get('public_image', ''))
        ground = image.endswith(('_tankmap.png', '_tankmap$hq')) or (
            image == '/map.img' and 'ground' in mapimg.map_kinds(self.win.data_root, scene))
        if not level or not ground or not any(
                key.startswith(level + '/') for key in self.keys):
            self.note.setText(f'{map_name(scene)} 暂无陆战回放，请返回地图库选择其他地图。')
            return
        self.task.setToolTip(f'{map_name(scene)} · 选择全部任务或单个任务')
        seen = set()
        self.task.addItem('全部任务', (scene, -1))
        for j, layout in enumerate(meta.get('public_layouts', [])):
            key = mission_key(meta['public_level'], layout)
            if key not in self.keys or key in seen:
                continue
            seen.add(key)
            label = mission_name(layout['name'])
            self.task.addItem(label, (scene, j))
            self.task.setItemData(self.task.count()-1, label, Qt.ToolTipRole)
        self.task.show()
        self.task.setCurrentIndex(0)
        self.load(0)

    def leave(self):
        self._zoom_timer.stop()
        self._motion.stop()
        self._geometry = None
        self._layer = None
        self.view.viewport().removeEventFilter(self)
        if getattr(self.view, 'replay_workspace', None) is self:
            self.view.viewport().setMouseTracking(self.previous_tracking)
        self.view.replay_workspace = None
        if self.win._map_locked and self.restore_layout and self.restore_layout[0] == self.win._scene:
            self.win.show_public_layout(self.restore_layout[1], difficulty='realistic')
            self.editor.select_displayed_task()
        self.restore_layout = None
        self.win._refresh_heatmap()
        self.box = self.anchor = self.hover = None
        self.events = []
        self.result = Selection()
        self.hide()
        self.view.viewport().update()

    def load(self, index):
        if index < 0:
            return
        self._zoom_timer.stop()
        self._motion.stop()
        self._geometry = None
        self._layer = None
        self.view.viewport().removeEventFilter(self)
        if getattr(self.view, 'replay_workspace', None) is self:
            self.view.viewport().setMouseTracking(self.previous_tracking)
        self.view.replay_workspace = None
        self.anchor = self.hover = self.box = None
        self.panel.hide()
        self.layer_controls.hide()
        self.events = []
        self.result = Selection()
        self.view.viewport().update()
        scene, j = self.task.itemData(index)
        meta = mapimg.read_meta(self.win.data_root, scene)
        try:
            if j < 0:
                events, cars, sides, count = read_map(self.path, meta['public_level'])
                self.task.setItemText(0, f'全部任务（{count}） · {map_name(scene)}')
                previous = self.editor._selected_layout_index() if scene == self.editor._current() else 0
                self.restore_layout = (scene, max(previous, 0))
            else:
                self.restore_layout = None
                layout = meta['public_layouts'][j]
                events, cars, sides = read_task(self.path, meta['public_level'], layout)
            self.total = len({r[0] for r in events})
            self.unknown = len({r[0] for r in events if not r[2]})
            if scene != self.win._scene or not self.win._map_locked or not self.view._base:
                self.win.choose_map(scene, j, difficulty='realistic')
            else:
                self.win.show_public_layout(j, difficulty='realistic')
                self.editor.select_displayed_task()
            with QSignalBlocker(self.panel):
                self.panel.set_data(events, cars, sides)
            self.events, self.cars = events, cars
        except (OSError, ValueError, IndexError, KeyError, TypeError, BadZipFile):
            logging.exception('Replay archive read failed')
            self.note.setText('无法读取此任务的回放数据')
            self.win._refresh_heatmap()
            return
        self.layer_controls.show()
        self.previous_tracking = self.view.viewport().hasMouseTracking()
        self.view.viewport().setMouseTracking(True)
        self.view.replay_workspace = self
        self.win._refresh_heatmap()
        self.view.viewport().installEventFilter(self)
        self.panel.show()
        self.refresh()

    def clear(self):
        self.hover = self.anchor = self.box = None
        self.refresh()

    def refresh(self):
        if not self.events:
            return
        filters = self.panel.filters()
        filters['through_end'] = filters['hi'] == self.panel.time_slider.maximum()
        self.result = r = select(self.events, self.cars, filters, self.box)
        self._layer = None
        self._geometry = None
        ranking = [(self.cars[key][0], count) for key, count in r.ranking.most_common(3)]
        self.panel.set_result(r.kills, r.deaths, len(r.games), self.total, self.unknown,
                              self.box is not None, ranking)
        self.view.viewport().update()

    def queue_zoom(self, steps, pos):
        # Apply each limit in order even if the wheel reverses at maximum zoom.
        pending = self._zoom_timer.isActive()
        start = self._target_zoom if pending else self.view._zoom
        self._target_zoom = self.view.wheel_target(start, steps)
        self.hover = QPointF(pos) if self.box and self.anchor is None and self._show_replay else None
        if not pending:
            self._zoom_timer.start(0)

    def _flush_zoom(self):
        self._zoom_timer.stop()
        if self.view.replay_workspace is self and self._target_zoom != self.view._zoom:
            self._moving()
            self.view.apply_wheel_zoom(self._target_zoom)

    def _moving(self):
        # Scroll blits can otherwise leave part of the old highlighted layer visible.
        if not self._motion.isActive():
            self.view.viewport().update()
        self._motion.start()

    def _settle(self):
        if getattr(self.view, 'replay_workspace', None) is self:
            if self._layer is not None:
                self._layer.hot = self._layer.hit(self.hover)
            self.view.viewport().update()

    def _request_layer(self, key):
        # One job at a time. A repaint after completion picks up the latest view.
        if self._rendering:
            return
        self._rendering = True
        result = self.result

        def render():
            try:
                layer = _render_layer(result, key)
            except Exception:
                logging.exception('Replay layer rendering failed')
                layer = None
            try:
                self._rendered.emit(result, key, layer)
            except RuntimeError:
                pass  # Widget already destroyed on shutdown.

        QThreadPool.globalInstance().start(render)

    def _accept_layer(self, result, key, layer):
        self._rendering = False
        if getattr(self.view, 'replay_workspace', None) is not self or self._motion.isActive():
            return
        if result is self.result and key == self._viewport_key():
            if layer is None:
                self._failed_render = key
            else:
                self._layer, self._view_key = layer, key
                layer.hot = layer.hit(self.hover)
        self.view.viewport().update()

    def _set_hover(self, pos):
        if pos is not None and not self._show_replay:
            return
        self.hover = pos
        if self._motion.isActive():
            return
        layer = self._layer
        if layer is None or self._view_key != self._viewport_key():
            return  # refresh() has already queued a full paint
        previous, current = layer.hot, layer.hit(pos)
        if previous == current:
            return
        layer.hot = current
        vp = self.view.viewport()
        if min(previous, current) < 0:
            vp.update()  # the opacity of the entire background changes
        else:
            vp.update(QRegion(layer.dirty_rect(previous)) | QRegion(layer.dirty_rect(current)))

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Leave:
            self._set_hover(None)
        if self._zoom_timer.isActive() and kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            self._flush_zoom()
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease,
                        QEvent.MouseButtonDblClick):
            return False
        if not self.win._map_locked or self.win._sidebar_page != 'library':
            return False
        if kind == QEvent.MouseMove and event.buttons() & Qt.MiddleButton:
            self.hover = None
            self._moving()
            return False
        if kind == QEvent.MouseButtonRelease and event.button() == Qt.MiddleButton:
            if self._motion.isActive() and self.box and self._show_replay:
                self.hover = QPointF(event.position())
            return False
        if kind == QEvent.MouseMove and self.anchor is None:
            if self.box:
                self._set_hover(None if event.buttons() else QPointF(event.position()))
            return False
        if kind != QEvent.MouseMove and event.button() != Qt.LeftButton:
            return False
        pos = self.view.mapToScene(event.position().toPoint())
        x, y = pos.x()/self.view._img_w, pos.y()/self.view._img_h
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if 0 <= x <= 1 and 0 <= y <= 1:
                self.anchor = x, y
                self._set_hover(None)
            return True
        if self.anchor is None:
            return True
        u, v = self.anchor
        x, y = max(0,min(1,x)), max(0,min(1,y))
        self.box = min(x,u), min(y,v), max(x,u), max(y,v)
        if kind == QEvent.MouseMove:
            # Move the rectangle over the cached layer. Commit the selection on release.
            watched.update()
            return True
        self.anchor = None
        if min(abs(x-u)*self.view._img_w, abs(y-v)*self.view._img_h)*self.view.transform().m11() < 3:
            self.box = None
        self.refresh()
        return True

    def _viewport_key(self):
        view = self.view
        vp = view.viewport()
        return (view.viewportTransform(), vp.size(), vp.devicePixelRatioF(), view._img_w, view._img_h)

    def paint(self, painter):
        show_replay = self._show_replay
        if not show_replay and not self.box:
            return
        view = self.view
        vp = view.viewport()
        key = self._viewport_key()
        transform = key[0]
        preview = show_replay and self._motion.isActive()
        needs_render = False
        if show_replay and not preview and (self._layer is None or self._view_key != key):
            if len(self.result.pairs) >= MotionGeometry.DENSE and self._failed_render != key:
                preview = True
                needs_render = True
            else:
                self._layer = _render_layer(self.result, key)
                self._view_key = key
                self._layer.hot = self._layer.hit(self.hover)
        if preview and self._geometry is None:
            self._geometry = MotionGeometry(self.result.points, self.result.pairs)
        painter.save()
        try:
            painter.resetTransform()
            if not self._heatmap_view:
                painter.fillRect(vp.rect(), QColor(5, 12, 22, 64))
            painter.setRenderHint(QPainter.Antialiasing)
            if self.box:
                x, y, u, v = self.box
                box = transform.mapRect(QRectF(x*view._img_w, y*view._img_h,
                                               (u-x)*view._img_w, (v-y)*view._img_h))
                if not self._heatmap_view:
                    draw_selection(painter, box)
            if show_replay:
                if preview:
                    self._geometry.draw(painter, transform, view._img_w, view._img_h)
                else:
                    self._layer.draw(painter)
            if self.box and self._heatmap_view:
                draw_selection(painter, box, fill=False)
        finally:
            painter.restore()
        if needs_render:
            self._request_layer(key)
