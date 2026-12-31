"""侧栏导航、标点方案与地图库共用的列间距和边距。"""
from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QMenu, QScrollArea, QSizePolicy, QStyle,
    QStyledItemDelegate, QStyleOptionComboBox, QStylePainter,
)

from ..i18n import tr
from . import theme


ACTION_INSET = 8
ACTION_GAP = 6


class _ColumnItem(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.displayAlignment = Qt.AlignmentFlag.AlignCenter

    # 列表不为菜单图标留空，保留上下各 4 像素的点击区域。
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        size.setHeight(max(size.height(), option.fontMetrics.height() + 8))
        return size


def add_action(row, control):
    # 不让按钮文案或下拉框里最长的选项挤宽单列。
    control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    row.addWidget(control, 1)


class CenteredCombo(QComboBox):
    """原生下拉框保留焦点、边框和箭头，文字按整个控件居中。"""

    def __init__(self):
        super().__init__()
        self.view().setObjectName("sidebarActionList")
        self.setItemDelegate(_ColumnItem(self))

    def paintEvent(self, event):
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self)
        metrics = self.fontMetrics()
        text = metrics.elidedText(option.currentText or self.placeholderText(),
                                  Qt.TextElideMode.ElideRight, max(0, arrow.left() - 6))
        # 只有长任务名或窄列会碰到箭头，此时给箭头留出两像素。
        text_right = (self.width() + metrics.horizontalAdvance(text) + 1) // 2
        rect = option.rect.translated(min(0, arrow.left() - 2 - text_right), 0)
        painter.drawItemText(rect, Qt.AlignmentFlag.AlignCenter, option.palette,
                             self.isEnabled(), text, QPalette.ColorRole.ButtonText)
        painter.end()


class ActionCombo(CenteredCombo):
    """用标准下拉列表展示操作。菜单只保存动作、子级和启用状态。"""

    def __init__(self, title):
        super().__init__()
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setAccessibleName(title)
        self._menu = QMenu(self)
        self._rows = []
        self.activated.connect(self._activate)

    def menu(self):
        return self._menu

    def initStyleOption(self, option):
        super().initStyleOption(option)
        option.currentText = self.accessibleName()

    def showPopup(self):
        self._show_actions(self._menu)

    def _show_actions(self, menu):
        if not self.isVisible():
            return
        with QSignalBlocker(self):
            self.clear()
            self._rows = []
            if menu is not self._menu:
                self.addItem(tr("‹ 返回上级"))
                self._rows.append(None)
            for action in menu.actions():
                if action.isSeparator():
                    continue
                # 宽栏优先完整名称，窄栏用短名称，悬停始终可读原文。
                label = action.text()
                if self.fontMetrics().horizontalAdvance(label) > self.width() - 24:
                    label = action.iconText()
                if action.menu():
                    label += " ›"
                elif action.isChecked():
                    label = "• " + label
                self.addItem(label)
                item = self.model().item(len(self._rows))
                item.setEnabled(action.isEnabled())
                if not action.isEnabled():
                    item.setForeground(QColor(theme.DIM))
                item.setToolTip(action.text())
                self._rows.append(action)
            self.setCurrentIndex(-1)
        self.view().window().setFixedWidth(self.width())
        super().showPopup()

    def _activate(self, index):
        if not 0 <= index < len(self._rows):
            return
        action = self._rows[index]
        self.setCurrentIndex(-1)
        if action is not None and not action.isEnabled():
            return
        submenu = self._menu if action is None else action.menu()
        if submenu:
            # 先等 Qt 收起当前列表，再在原位打开下一层。
            QTimer.singleShot(0, self, lambda: self._show_actions(submenu))
        else:
            action.trigger()

    def wheelEvent(self, event):
        # 关闭时滚轮与方向键都不能直接触发操作。
        event.ignore()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space,
                           Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_F4):
            self.showPopup()
            event.accept()
        else:
            event.ignore()


class SidebarNavigation(QHBoxLayout):
    """三组各两个入口，与当前滚动页的三列操作共用可见宽度。"""

    def __init__(self, buttons, context_row):
        super().__init__()
        self.setSpacing(ACTION_GAP)
        self._context_row = context_row
        self._viewport = None
        for index in range(0, len(buttons), 2):
            pair = QHBoxLayout()
            pair.setSpacing(ACTION_GAP)
            for button in buttons[index:index + 2]:
                pair.addWidget(button, 1)
            self.addLayout(pair, 1)

    def follow_page(self, page):
        if self._viewport is not None:
            self._viewport.removeEventFilter(self)
        self._viewport = page.viewport() if isinstance(page, QScrollArea) else None
        if self._viewport is not None:
            self._viewport.installEventFilter(self)
        self._align()

    def eventFilter(self, watched, event):
        if watched is self._viewport and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._align()
        return super().eventFilter(watched, event)

    def _align(self):
        left = right = ACTION_INSET
        if self._viewport is not None and self._viewport.isVisible():
            viewport = self._viewport
            left += viewport.x()
            right += viewport.parentWidget().width() - viewport.x() - viewport.width()
        self.setContentsMargins(left, 0, right, 0)
        self._context_row.setContentsMargins(left, 0, right, 0)
