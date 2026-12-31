"""Import a share code with a separate, read-only map preview."""
from pathlib import Path

from PySide6.QtCore import QPointF, QSignalBlocker, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (
    QFileDialog, QMessageBox, QTreeWidget, QTreeWidgetItem,
    QComboBox, QDialog, QGraphicsItem, QGraphicsScene, QGraphicsView,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..i18n import map_name, tr
from ..agent import mapimg
from ..store import batch_import, share_code, plan_files
from .marker_icons import OUT_PX, marker_pixmap
from .area_items import AreaItem
from ..store.sniper_sectors import linked_sectors
from .sniper_targets import layout_fan
from .scheme_path_item import SchemePathItem, visible_link_pairs


class _Preview(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.path_items: list[SchemePathItem] = []
        self.fans = []
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMinimumHeight(260)

    def fit(self):
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._layout_paths()

    def _layout_paths(self):
        for item in self.fans:
            rect = self.sceneRect()
            layout_fan(item, rect.width(), rect.height(), self.transform().m11())
        for item in self.path_items:
            item.layout(self.transform().m11(), OUT_PX / 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.scene().sceneRect().isEmpty():
            self.fit()

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        if .02 < self.transform().m11() * factor < 20:
            self.scale(factor, factor)
            self._layout_paths()
        event.accept()


def plan_paths(event):
    urls = event.mimeData().urls()
    if urls and all(u.isLocalFile() and u.toLocalFile().lower().endswith(plan_files.SUFFIXES) for u in urls):
        return [u.toLocalFile() for u in urls]
    return []


def open_batch(win, parent, paths=None, texts=None):
    try:
        if texts is None:
            if paths is None:
                paths, _ = QFileDialog.getOpenFileNames(parent, tr('选择一份或多份方案清单'), '', 'MD / JSON / TXT (*.md *.markdown *.json *.txt)')
            if not paths:
                return False
            texts = batch_import.read_files(paths)
        rows = batch_import.review(win.data_root, texts)
    except (OSError, ValueError) as exc:
        QMessageBox.warning(parent, tr('批量导入方案'), tr('读取清单失败，请使用 UTF-8 编码。{0}', exc))
        return False
    dialog = _BatchDialog(parent, win, rows)
    try:
        return dialog.exec() == QDialog.Accepted
    finally:
        dialog.deleteLater()


class _BatchDialog(QDialog):
    def __init__(self, parent, win, rows):
        super().__init__(parent)
        self.win = win
        self.setWindowTitle(tr('批量导入方案'))
        self.resize(780, 540)
        body = QVBoxLayout(self)
        self.options = []
        self.code_only = {id(r.plan) for r in rows if r.plan and r.code_only}
        new = sum(r.plan is not None for r in rows)
        repeated = sum(r.duplicate for r in rows)
        body.addWidget(QLabel(tr('可新增 {0} 条　·　重复 {1} 条　·　无法导入 {2} 条',
                                 new, repeated, len(rows)-new-repeated)))
        hint = QLabel(tr('只追加勾选的方案。完整文件保留标签和备注，原方案不变。'))
        hint.setWordWrap(True)
        body.addWidget(hint)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setHeaderLabels([tr('地图'), tr('方案名称'), tr('状态')])
        self.table.setColumnWidth(0, 188)
        self.table.setColumnWidth(1, 342)
        body.addWidget(self.table, 1)
        for row in sorted(rows, key=lambda r: (r.duplicate, r.scene)):
            status = row.issue or (tr('重复，已跳过') if row.duplicate else
                                   tr('已匹配任务') if row.plan.task_ids else tr('通用方案'))
            item = QTreeWidgetItem(self.table, [map_name(row.scene) if row.scene else '—',
                                                row.title or '—', status])
            item.setToolTip(1, row.title)
            item.setToolTip(2, status)
            if row.plan is not None:
                item.setCheckState(0, Qt.Checked)
                self.options.append((item, row.plan))
        actions = QHBoxLayout()
        self.toggle = QPushButton(tr('全不选'))
        self.toggle.clicked.connect(self._toggle)
        actions.addWidget(self.toggle)
        actions.addStretch()
        cancel = QPushButton(tr('关闭'))
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.commit = QPushButton()
        self.commit.setProperty('primary', True)
        self.commit.clicked.connect(self.apply_import)
        actions.addWidget(self.commit)
        body.addLayout(actions)
        self.table.itemChanged.connect(self._update)
        self._update()

    def _selected(self):
        return [p for item, p in self.options if item.checkState(0) == Qt.Checked]

    def _update(self):
        count = len(self._selected())
        self.toggle.setEnabled(bool(self.options))
        self.toggle.setText(tr('全不选') if count else tr('全选'))
        self.commit.setEnabled(bool(count))
        self.commit.setText(tr('导入所选 {0} 条', count))

    def _toggle(self):
        state = Qt.Unchecked if self._selected() else Qt.Checked
        with QSignalBlocker(self.table):
            for item, _ in self.options:
                item.setCheckState(0, state)
        self._update()

    def apply_import(self):
        plans = self._selected()
        win = self.win
        if any(p.scene == win._scene for p in plans) and win.persist_schemes() is False:
            return
        added, failures = batch_import.append_selected(win.data_root, plans, code_only=self.code_only)
        if win._scene in added:
            win._schemes.extend(added[win._scene])
            win._refresh_scheme_list()
        summary = tr('已添加 {0} 条方案，覆盖 {1} 张地图', sum(map(len, added.values())), len(added))
        win.statusBar().showMessage(summary, 8000)
        if failures:
            details = '\n'.join(f'{k} · {v}' for k, v in failures.items())
            QMessageBox.warning(self, tr('部分地图未保存'), summary + '\n' + details)
            return
        self.accept()


class ImportSchemeDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.preview_scheme = None
        self.saved_scheme = None
        self.setWindowTitle(tr("导入标点方案"))
        self.resize(820, 760)
        body = QVBoxLayout(self)
        self.setAcceptDrops(True)
        self.batch_button = QPushButton(tr('批量导入 MD / JSON / TXT…　可多选或拖入清单'))
        self.batch_button.clicked.connect(self.choose_files)
        body.addWidget(self.batch_button)
        body.addWidget(QLabel(tr("1. 选择地图")))
        self.maps = QComboBox()
        for scene, _ in mapimg.list_maps(win.data_root):
            self.maps.addItem(map_name(scene), scene)
        index = self.maps.findData(win._scene)
        if index >= 0:
            self.maps.setCurrentIndex(index)
        body.addWidget(self.maps)
        body.addWidget(QLabel(tr("2. 粘贴分享码")))
        self.code = QPlainTextEdit()
        self.code.setAcceptDrops(False)
        self.code.setPlaceholderText(tr("WT1.… 至 WT5.…（支持汉字短码）"))
        self.code.setMaximumHeight(90)
        body.addWidget(self.code)
        self.preview_button = QPushButton(tr("3. 预览方案"))
        self.preview_button.clicked.connect(self.show_preview)
        body.addWidget(self.preview_button)
        self.preview = _Preview()
        body.addWidget(self.preview, 1)
        self.message = QLabel(tr("请核对标点、路线和区域与地形的位置。滚轮缩放，拖动查看。"))
        self.message.setWordWrap(True)
        body.addWidget(self.message)
        self.name = QLineEdit(tr("导入的方案"))
        self.name.setPlaceholderText(tr("新方案名称"))
        body.addWidget(self.name)
        row = QHBoxLayout()
        self.save_button = QPushButton(tr("4. 保存为新方案"))
        self.save_button.setProperty("primary", True)
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.save_scheme)
        close = QPushButton(tr("取消"))
        close.clicked.connect(self.reject)
        row.addWidget(self.save_button)
        row.addWidget(close)
        body.addLayout(row)
        self.maps.currentIndexChanged.connect(self.invalidate)
        self.code.textChanged.connect(self.invalidate)
        if not self.maps.count():
            self.preview_button.setEnabled(False)
            self.message.setText(tr("地图库中还没有底图，请先收录地图。"))

    def choose_files(self):
        if open_batch(self.win, self):
            self.accept()

    def dragEnterEvent(self, event):
        if plan_paths(event):
            event.setDropAction(Qt.CopyAction)
            event.accept()

    def dropEvent(self, event):
        paths = plan_paths(event)
        if paths:
            event.setDropAction(Qt.CopyAction)
            event.accept()
            if open_batch(self.win, self, paths):
                self.accept()

    def invalidate(self, *_args):
        self.preview_scheme = None
        self.save_button.setEnabled(False)
        self.preview.path_items.clear()
        self.preview.fans.clear()
        self.preview.scene().clear()
        self.message.setText(tr("请点击预览，核对所选地图上的标点、路线和区域。"))

    def show_preview(self):
        self.invalidate()
        text = self.code.toPlainText().strip()
        if text.startswith(('{', '[')) or ('\n' in text and not batch_import.CODE.match(text)):
            if open_batch(self.win, self, texts=[text]):
                self.accept()
            return
        scene = self.maps.currentData()
        if not scene:
            return
        try:
            scheme = share_code.decode(text, scene)
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        base = QPixmap(str(mapimg.map_cache_path(self.win.data_root, scene)))
        if base.isNull():
            self.message.setText(tr("所选地图的底图无法读取，请重新选择地图。"))
            return
        canvas = self.preview.scene()
        canvas.addPixmap(base)
        canvas.setSceneRect(0, 0, base.width(), base.height())
        fans = {a.id for a in linked_sectors(scheme).values()}
        for area in scheme.areas:
            item = AreaItem(area, base.width(), base.height())
            canvas.addItem(item)
            if area.id in fans:
                self.preview.fans.append(item)
        points = {marker.id: QPointF(marker.cx * base.width(), marker.cy * base.height())
                  for marker in scheme.markers}
        types = {marker.id: marker.type for marker in scheme.markers}
        for link, reverse in visible_link_pairs(scheme.paths):
            if link.from_id in points and link.to_id in points:
                line = SchemePathItem(link, points[link.from_id], points[link.to_id],
                                      types[link.from_id], types[link.to_id], reverse)
                line.setZValue(2)
                canvas.addItem(line)
                self.preview.path_items.append(line)
        for marker in scheme.markers:
            item = canvas.addPixmap(marker_pixmap(marker.type))
            item.setOffset(-OUT_PX / 2, -OUT_PX / 2)
            item.setPos(points[marker.id])
            item.setZValue(3)
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.preview.fit()
        self.preview_scheme = scheme
        self.save_button.setEnabled(True)
        hint = tr(" 保存后可通过「绑定任务…」为出生区选择对应任务。") if any(a.type == "rally" for a in scheme.areas) else ""
        self.message.setText(tr('{0} · {1} 个标点 · {2} 条可见连线 · {3} 个区域。确认位置后保存。{4}', scene, len(scheme.markers), sum((link.enabled for link in scheme.paths)), len(scheme.areas), hint))

    def save_scheme(self):
        scheme = self.preview_scheme
        if scheme is None:
            return
        scheme.name = self.name.text().strip() or tr("导入的方案")
        try:
            self.win.save_imported_scheme(scheme)
        except (OSError, ValueError) as exc:
            self.message.setText(tr('保存失败，可以重试。{0}', exc))
            return
        self.saved_scheme = scheme
        self.accept()


def open_export(win):
    dialog = _ExportDialog(win)
    try:
        return dialog.exec() == QDialog.Accepted
    finally:
        dialog.deleteLater()


class _ExportDialog(QDialog):
    """Select from a snapshot. Changing filters never writes to the local library."""
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(tr('导出方案'))
        self.resize(750, 500)
        body = QVBoxLayout(self)
        hint = QLabel(tr('两种格式都包含标点标签、备注和任务绑定。分享前请检查私人内容。'))
        hint.setWordWrap(True)
        body.addWidget(hint)
        row = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItems([tr('当前方案'), tr('当前地图'), tr('全部地图')])
        self.scope.setCurrentIndex(0 if win._current else 1 if win._scene else 2)
        row.addWidget(self.scope)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('筛选地图、方案、标点或备注'))
        row.addWidget(self.search, 1)
        body.addLayout(row)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setHeaderLabels([tr('地图'), tr('方案名称'), tr('标点 / 连线 / 区域')])
        self.table.setColumnWidth(0, 180)
        self.table.setColumnWidth(1, 360)
        body.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.toggle = QPushButton(tr('全不选'))
        self.toggle.clicked.connect(self._toggle)
        row.addWidget(self.toggle)
        row.addStretch()
        close = QPushButton(tr('取消'))
        close.clicked.connect(self.reject)
        row.addWidget(close)
        self.save = QPushButton()
        self.save.setProperty('primary', True)
        self.save.clicked.connect(self._save)
        row.addWidget(self.save)
        body.addLayout(row)
        self.table.itemChanged.connect(self._update)
        self.scope.currentIndexChanged.connect(self._load)
        self.search.textChanged.connect(self._filter)
        self._load()

    def _load(self):
        win = self.win
        scope = self.scope.currentIndex()
        with QSignalBlocker(self.table):
            self.table.clear()
            self.options = []
            if scope == 0:
                plans = [win._current] if win._current else []
            elif scope == 1:
                plans = list(win._schemes)
            else:
                try:
                    plans = batch_import.library_snapshot(win.data_root, win._scene, win._schemes)
                except (OSError, ValueError) as exc:
                    QMessageBox.warning(self, tr('导出失败'), str(exc))
                    plans = []
            for p in plans:
                counts = f'{len(p.markers)} / {len(p.paths)} / {len(p.areas)}'
                item = QTreeWidgetItem(self.table, [map_name(p.scene), p.name, counts])
                item.setToolTip(1, p.name)
                item.setCheckState(0, Qt.Checked)
                fields = [p.scene, map_name(p.scene), p.name, *p.task_ids]
                fields.extend(m.label + ' ' + m.note for m in p.markers)
                self.options.append((item, p, ' '.join(fields).casefold()))
        self._filter()

    def _filter(self):
        query = self.search.text().strip().casefold()
        for item, _, text in self.options:
            item.setHidden(query not in text)
        self._update()

    def _selected(self):
        return [p for item, p, _ in self.options
                if not item.isHidden() and item.checkState(0) == Qt.Checked]

    def _update(self):
        count = len(self._selected())
        self.toggle.setText(tr('全不选') if count else tr('全选'))
        self.save.setEnabled(bool(count))
        self.save.setText(tr('导出所选 {0} 条…', count))

    def _toggle(self):
        state = Qt.Unchecked if self._selected() else Qt.Checked
        with QSignalBlocker(self.table):
            for item, _, _ in self.options:
                if not item.isHidden():
                    item.setCheckState(0, state)
        self._update()

    def _save(self):
        plans = self._selected()
        if not plans:
            return
        name = plans[0].name if len(plans) == 1 else tr('战术方案合集')
        filename, filetype = QFileDialog.getSaveFileName(
            self, tr('导出方案'), mapimg.safe_scene_name(name)[:90], 'Markdown (*.md);;JSON (*.json)')
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() not in ('.md', '.markdown', '.json'):
            path = Path(filename + ('.json' if filetype.startswith('JSON') else '.md'))
            if path.exists() and QMessageBox.question(
                    self, tr('导出方案'), tr('文件已存在，是否替换？\n{0}', str(path))) != QMessageBox.Yes:
                return
        try:
            plan_files.export_file(self.win.data_root, path, plans)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr('导出失败'), str(exc))
            return
        self.win.statusBar().showMessage(tr('已导出 {0} 套方案至 {1}', len(plans), str(path)), 10000)
        self.accept()
