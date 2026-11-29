"""Keep map editing submenus open while the pointer moves toward them."""

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QMenu


_AIM_SIDE_INSET = 16
_AIM_VERTICAL_MARGIN = 8


class AimMenu(QMenu):
    def __init__(self, *args):
        super().__init__(*args)
        self._popup_bounds = None
        self._opens_left = False
        self._last_mouse = None
        self._aim_origin = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._hover_timer.setInterval(300)
        self._hover_timer.timeout.connect(self._settle_hover)
        self.aboutToHide.connect(self._reset_hover)

    def add_submenu(self, title):
        submenu = AimMenu(title, self)
        self.addMenu(submenu)
        return submenu

    def exec_in_bounds(self, anchor, bounds):
        screen = QGuiApplication.screenAt(anchor)
        self._popup_bounds = bounds.intersected(screen.availableGeometry()) if screen else bounds
        if self._popup_bounds.isEmpty():
            return self.exec(anchor)
        size = self.sizeHint()
        x, y = anchor.x(), anchor.y()
        if x + size.width() > self._popup_bounds.right() + 1:
            x -= size.width()
        if y + size.height() > self._popup_bounds.bottom() + 1:
            y -= size.height()
        return self.exec(self._bounded_position(x, y, size))

    def _bounded_position(self, x, y, size):
        bounds = self._popup_bounds
        return QPoint(
            max(bounds.left(), min(x, bounds.right() + 1 - size.width())),
            max(bounds.top(), min(y, bounds.bottom() + 1 - size.height())),
        )

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if not isinstance(parent, AimMenu):
            return

        origin = parent._last_mouse
        parent._hover_timer.stop()
        parent._aim_origin = None
        if origin is not None and parent.actionAt(parent.mapFromGlobal(origin)) == self.menuAction():
            parent._aim_origin = origin
        if not parent._popup_bounds:
            return

        self._popup_bounds = parent._popup_bounds
        parent_rect = parent.frameGeometry()
        left_space = parent_rect.left() - self._popup_bounds.left()
        right_space = self._popup_bounds.right() - parent_rect.right()
        width = self.width()
        if left_space >= width and right_space >= width:
            self._opens_left = parent._opens_left
        else:
            self._opens_left = left_space > right_space
        x = parent_rect.left() - width if self._opens_left else parent_rect.right() + 1
        y = parent.mapToGlobal(parent.actionGeometry(self.menuAction()).topLeft()).y()
        self.move(self._bounded_position(x, y, self.size()))

    def _reset_hover(self):
        self._hover_timer.stop()
        self._last_mouse = None
        self._aim_origin = None

    def _reset_ancestor_hover(self):
        parent = self.parentWidget()
        while isinstance(parent, AimMenu):
            parent._reset_hover()
            parent = parent.parentWidget()

    def _toward_submenu(self, origin, current, submenu):
        bounds = submenu.frameGeometry()
        opens_left = bounds.center().x() < self.frameGeometry().center().x()
        direction = -1 if opens_left else 1
        edge_x = bounds.right() if opens_left else bounds.left()
        edge_distance = (edge_x - origin.x()) * direction
        progress_x = (current.x() - origin.x()) * direction
        inset = min(_AIM_SIDE_INSET, bounds.width() - 1)
        if edge_distance <= 0 or not 0 < progress_x <= edge_distance + inset:
            return False

        # Continue both sides of the triangle into the submenu at the same angle.
        progress = progress_x / edge_distance
        top = origin.y() + (bounds.top() - _AIM_VERTICAL_MARGIN - origin.y()) * progress
        bottom = origin.y() + (bounds.bottom() + _AIM_VERTICAL_MARGIN - origin.y()) * progress
        return top <= current.y() <= bottom

    def mouseMoveEvent(self, event):
        local = event.position().toPoint()
        current = event.globalPosition().toPoint()
        if event.buttons():
            super().mouseMoveEvent(event)
            return
        if not self.rect().contains(local):
            parent = self.parentWidget()
            while isinstance(parent, AimMenu):
                if parent.frameGeometry().contains(current):
                    # Keep Qt's routing when the grabbed popup receives an ancestor's move.
                    super().mouseMoveEvent(event)
                    return
                parent = parent.parentWidget()
            # A move outside the cascade would otherwise start Qt's submenu close timer.
            self._reset_hover()
            self._reset_ancestor_hover()
            event.accept()
            return

        self._reset_ancestor_hover()
        previous, self._last_mouse = self._last_mouse, current
        active = self.activeAction()
        submenu = active.menu() if active else None
        if submenu is None or not submenu.isVisible():
            self._hover_timer.stop()
            self._aim_origin = None
            super().mouseMoveEvent(event)
            return

        hovered = self.actionAt(local)
        if hovered == active:
            self._hover_timer.stop()
            if self._aim_origin is None:
                self._aim_origin = current
        elif current != previous:
            self._hover_timer.stop()
            origin = self._aim_origin if self._aim_origin is not None else previous
            selectable = hovered and hovered.isEnabled() and not hovered.isSeparator()
            if origin is not None and self._toward_submenu(origin, current, submenu):
                # Keep the apex from the departure so small vertical steps do not narrow the triangle.
                self._aim_origin = origin
                if selectable:
                    self._hover_timer.start()
            else:
                self._aim_origin = None
                if selectable:
                    # QMenu opens the selected submenu immediately via setActiveAction.
                    self.setActiveAction(hovered)
        event.accept()

    def _settle_hover(self):
        self._aim_origin = None
        current = QCursor.pos()
        if self.isVisible() and current == self._last_mouse:
            hovered = self.actionAt(self.mapFromGlobal(current))
            if hovered and hovered.isEnabled() and not hovered.isSeparator():
                self.setActiveAction(hovered)

    def mousePressEvent(self, event):
        self._reset_hover()
        self._reset_ancestor_hover()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        self._reset_hover()
        self._reset_ancestor_hover()
        super().keyPressEvent(event)
