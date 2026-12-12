"""侧栏滚轮：按指针落点滚动，嵌套滚动区悬停即滚。

设计要点：

* 滚轮永远按**指针落点**决定行为，与键盘焦点无关。页面空白、文字、按钮、
  页边等收到滚轮时可靠地滚动当前侧栏页面；页面到头也不会穿透到地图画布。
* 滑块、数值框、关闭的下拉框只有被左键点击或 Tab/Backtab 明确选中，且指针
  仍在同一控件（含其内层编辑子控件）里时才走 Qt 原生改值。指针移开就取消
  激活和边框，但**不**抢/清键盘焦点，也不打断拖拽或已展开的下拉。
* 所有嵌套的 QAbstractScrollArea（地图库缩略图、方案、标点、名单、事件流、
  以及它们的滚动条）悬停即滚：能沿方向滚就只滚内层；内层到边/无溢出时同一
  滚轮交给外层；外层也到边时消费掉，避免意外改值或穿透。
* 普通滚轮角度增量交给 QScrollBar 的原生实现（步长、余量累计保持一致）；
  高精度触控板的 pixelDelta 按像素滚动。横向滚轮、地图画布、弹窗和其它窗口
  不受影响。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRectF, Qt
from PySide6.QtGui import QColor, QCursor, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox,
    QApplication, QComboBox, QFrame, QPlainTextEdit, QScrollArea, QScrollBar, QWidget,
)


_LINE_CARRY = "sidebarWheelLineCarry"


class _SelectionOutline(QFrame):
    """覆盖在选中控件之上的透明圆角边框，不参与布局也不接收鼠标。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("sidebarWheelSelectionOutline")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self.setStyleSheet("background: transparent; border: none;")
        self._color = QColor("#6f84ae")

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(self._color, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 4, 4
        )


class SidebarWheelFilter(QObject):
    """让当前侧栏页面的滚轮按指针落点工作。"""

    def __init__(self, stack):
        super().__init__(stack)
        self._stack = stack
        self._app = QApplication.instance()
        self._selected = None
        self._outline = None
        self._selection_token = None
        self._watching = False
        self._tab_navigation = False
        stack.installEventFilter(self)
        stack.destroyed.connect(self._detach)
        stack.currentChanged.connect(self._on_page_changed)
        if stack.isVisible():
            self._watch_page(True)

    def _watch_page(self, visible):
        if self._app is None or self._watching == visible:
            return
        self._watching = visible
        if not visible:
            self._tab_navigation = False
            self._app.removeEventFilter(self)
            self._clear_selection()
            return
        self._app.installEventFilter(self)
        page = self._current_page()
        if page is not None:
            # 子控件的 Show 事件可能先于侧栏容器到达。
            for control in (page.findChildren(QComboBox)
                            + page.findChildren(QAbstractSpinBox)
                            + page.findChildren(QAbstractSlider)):
                self._on_show(control)

    def _detach(self, *_args):
        """窗口销毁时主动摘下全局过滤器，避免 QApplication 留下悬空指针。"""
        app = self._app
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
        self._watching = False
        self._app = None
        self._clear_selection()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self._stack:
            if kind == QEvent.Type.Show:
                self._watch_page(True)
            elif kind == QEvent.Type.Hide:
                self._watch_page(False)
            return False
        if not self._watching or self._app is None:
            return False
        if kind == QEvent.Type.Wheel:
            return self._on_wheel(watched, event)
        if kind == QEvent.Type.MouseButtonPress:
            self._on_press(watched, event)
            return False
        if kind == QEvent.Type.MouseButtonRelease:
            self._on_release(watched, event)
            return False
        if kind == QEvent.Type.MouseMove:
            if self._selected is not None:
                self._on_move(watched, event)
            return False
        if kind == QEvent.Type.Leave:
            if self._selected is not None:
                self._on_leave(watched)
            return False
        if kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            # Qt 隐藏或禁用焦点控件时也会发送 TabFocusReason。
            self._tab_navigation = (kind == QEvent.Type.KeyPress and
                                    event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab))
            return False
        if kind == QEvent.Type.FocusIn:
            self._on_focus(watched, event)
            if isinstance(watched, QWidget):
                self._tab_navigation = False
            return False
        if kind in (QEvent.Type.Hide, QEvent.Type.EnabledChange, QEvent.Type.ParentChange):
            if self._selected is not None and watched is self._selected:
                self._clear_selection()
            return False
        if kind == QEvent.Type.Resize:
            if self._selected is not None and watched is self._selected:
                self._sync_outline()
            return False
        if kind == QEvent.Type.Show:
            self._on_show(watched)
            return False
        return False

    def _on_show(self, watched):
        """把页面内默认 WheelFocus 的控件改为 StrongFocus：保留点击/Tab 聚焦，
        但鼠标滚轮经过时不再隐式抢走焦点。"""
        if not isinstance(watched, (QComboBox, QAbstractSpinBox, QAbstractSlider)):
            return
        if isinstance(watched, QScrollBar):
            return
        if watched.focusPolicy() != Qt.FocusPolicy.WheelFocus:
            return
        page = self._current_page()
        if page is None:
            return
        content = page.widget()
        if content is None or QWidget.window(watched) is not page.window():
            return
        if not (watched is content or content.isAncestorOf(watched)):
            return
        watched.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    # ---- 滚轮 ----

    def _on_wheel(self, watched, event):
        # 下拉弹窗、地图/对话框等其它窗口保持原生滚轮行为。
        if self._app.activePopupWidget() is not None:
            return False
        page = self._current_page()
        if page is None or not isinstance(watched, QWidget):
            return False
        target = self._pointer_target(page, watched, event)
        if target is None:
            return False

        selected = self._selected
        owner = self._value_owner(target, page)
        if selected is not None:
            if owner is selected and self._usable(selected):
                return False  # 已明确选中，且指针仍在同一控件内：原生改值
            self._clear_selection()
        if owner is not None and self._combo_open(owner):
            return False  # 展开的下拉自己处理，不能被页面抢走

        if not self._vertical_wheel(event):
            if owner is None:
                return False
            # 横向滚轮也能调节 Qt 滑块。未主动选中时不允许改值。
            event.accept()
            return True

        down = self._wheel_down(event)
        targets = self._scroll_chain(target, page)
        for area in targets:
            if not self._usable(area):
                continue
            bar = area.verticalScrollBar()
            if self._can_scroll(bar, down):
                self._scroll_area(area, bar, event)
                event.accept()
                return True
        # 内层和外层都到边：消费掉，避免穿透或落到别处改值。
        event.accept()
        return True

    @staticmethod
    def _vertical_wheel(event):
        pixel = event.pixelDelta()
        angle = event.angleDelta()
        if not pixel.y() and not angle.y():
            return False
        return abs(angle.x()) <= abs(angle.y()) and abs(pixel.x()) <= abs(pixel.y())

    @staticmethod
    def _wheel_down(event):
        delta = event.pixelDelta().y() or event.angleDelta().y()
        return delta < 0

    def _scroll_chain(self, widget, page):
        """从命中控件沿 parentWidget 向上收集嵌套滚动区（近→远，含页面自身）。"""
        chain = []
        current = widget
        while isinstance(current, QWidget):
            if isinstance(current, QAbstractScrollArea) and not isinstance(current, QScrollBar):
                chain.append(current)
            if current is page:
                break
            current = current.parentWidget()
        return chain

    @staticmethod
    def _can_scroll(bar, down):
        try:
            if bar is None or not bar.isEnabled() or bar.maximum() <= bar.minimum():
                return False
            return bar.value() < bar.maximum() if down else bar.value() > bar.minimum()
        except RuntimeError:
            return False

    def _scroll_area(self, area, bar, event):
        """滚动一个嵌套区/页面；普通滚轮交给 QScrollBar 的原生步长。"""
        pixel = event.pixelDelta().y()
        if not pixel:
            bar.wheelEvent(QWheelEvent(event))
            return
        line = self._line_height(area)
        if not line:
            bar.setValue(bar.value() - pixel)
            return
        # 行单位的滚动条：按近似行高折算，不足一行的部分留给下一次。
        carry = int(bar.property(_LINE_CARRY) or 0)
        total = pixel + (carry if carry * pixel > 0 else 0)
        rows = int(total / line)  # 两个方向都向零取整，避免向下滚 1px 就跳一行。
        bar.setProperty(_LINE_CARRY, total - rows * line)
        if rows:
            bar.setValue(bar.value() - rows)

    @staticmethod
    def _line_height(area):
        """滚动条以行为单位的区域（QPlainTextEdit、ScrollPerItem 列表）返回近似行高。"""
        if not isinstance(area, QPlainTextEdit):
            if not (isinstance(area, QAbstractItemView)
                    and area.verticalScrollMode() == QAbstractItemView.ScrollMode.ScrollPerItem):
                return 0
        return max(1, area.fontMetrics().lineSpacing())

    # ---- 指针落点 ----

    def _pointer_target(self, page, watched, event):
        if not isinstance(watched, QWidget):
            return None
        if QWidget.window(watched) is not page.window():
            return None
        if watched is not page and not page.isAncestorOf(watched):
            return None
        local = page.mapFromGlobal(event.globalPosition().toPoint())
        if page.rect().contains(local):
            hit = page.childAt(local)
            if isinstance(hit, QWidget):
                return hit
        return watched

    # ---- 选中/激活 ----

    def _on_press(self, watched, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if not isinstance(watched, QWidget):
            return
        if self._app.activePopupWidget() is not None:
            return
        page = self._current_page()
        if page is None:
            return
        if QWidget.window(watched) is not self._stack.window():
            return  # 其它窗口/对话框不受影响
        owner = self._value_owner(watched, page)
        if owner is not None:
            self._select(owner)
            return
        if self._selected is not None:
            # 事件向上冒泡时仍会落到父控件；只有真正点在选中控件外才清除。
            if self._press_inside_selected(event):
                return
            self._clear_selection()

    def _on_release(self, watched, event):
        if self._selected is None or not isinstance(watched, QWidget):
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._app.activePopupWidget() is not None:
            return
        if not self._pointer_inside(self._selected, event):
            self._clear_selection()

    def _press_inside_selected(self, event):
        selected = self._selected
        if selected is None:
            return False
        return self._pointer_inside(selected, event)

    @staticmethod
    def _pointer_inside(widget, event):
        try:
            local = widget.mapFromGlobal(event.globalPosition().toPoint())
            return widget.rect().contains(local)
        except (AttributeError, RuntimeError):
            return False

    def _on_move(self, _watched, event):
        selected = self._selected
        if selected is None:
            return
        if self._app.activePopupWidget() is not None:
            return  # 下拉/菜单展开期间不要取消
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            return  # 拖拽中指针可以暂时离开
        if not self._usable(selected):
            self._clear_selection()
            return
        if not self._pointer_inside(selected, event):
            # 只取消滚轮激活和边框；键盘焦点保持不动。
            self._clear_selection()

    def _on_leave(self, watched):
        """普通悬停不一定有 MouseMove 事件，用 Leave 兜底判断指针是否离开。"""
        selected = self._selected
        if selected is None or not isinstance(watched, QWidget):
            return
        if not (watched is selected or selected.isAncestorOf(watched)):
            return
        if self._app.activePopupWidget() is not None:
            return
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            return
        if not self._usable(selected):
            self._clear_selection()
            return
        try:
            # underMouse() 把“指针在子控件里”仍算作在选中控件内。
            if selected.underMouse():
                return
            inside = selected.rect().contains(selected.mapFromGlobal(QCursor.pos()))
        except RuntimeError:
            inside = False
        if not inside:
            self._clear_selection()

    def _on_focus(self, watched, event):
        if not isinstance(watched, QWidget):
            return
        if self._app.activePopupWidget() is not None:
            return
        page = self._current_page()
        if page is None:
            return
        if QWidget.window(watched) is not self._stack.window():
            return
        owner = self._value_owner(watched, page)

        reason = event.reason()
        if self._tab_navigation and owner is not None and reason in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        ):
            self._select(owner)
            return

        if self._selected is None:
            return
        if watched is self._selected or self._selected.isAncestorOf(watched):
            return
        self._clear_selection()

    def _select(self, owner):
        if not self._usable(owner):
            return
        if self._selected is owner and self._outline is not None:
            self._sync_outline()
            return
        self._clear_selection()
        outline = _SelectionOutline(owner)
        token = object()
        self._selected = owner
        self._outline = outline
        self._selection_token = token
        # 控件被销毁时子边框随之销毁，借此清掉悬空引用。
        outline.destroyed.connect(lambda *_args, t=token: self._on_outline_destroyed(t))
        self._sync_outline()

    @staticmethod
    def _usable(widget):
        try:
            return widget is not None and widget.isVisible() and widget.isEnabled()
        except RuntimeError:
            return False

    def _sync_outline(self):
        owner = self._selected
        outline = self._outline
        if owner is None or outline is None:
            return
        try:
            outline.setGeometry(owner.rect())
            outline.show()
            outline.raise_()
        except RuntimeError:
            self._clear_selection()

    def _clear_selection(self):
        outline = self._outline
        self._selected = None
        self._outline = None
        self._selection_token = None
        if outline is None:
            return
        try:
            outline.hide()
            outline.deleteLater()
        except RuntimeError:
            pass

    def _on_outline_destroyed(self, token):
        if token is not self._selection_token:
            return
        self._selected = None
        self._outline = None
        self._selection_token = None

    def _on_page_changed(self, *_args):
        self._clear_selection()

    # ---- 探测 ----

    def _current_page(self):
        page = self._stack.currentWidget()
        return page if isinstance(page, QScrollArea) else None

    @classmethod
    def _value_owner(cls, widget, page):
        """从命中控件向上找最近的可改值控件；页面/视口自身不算。"""
        if not isinstance(widget, QWidget):
            return None
        content = page.widget()
        if content is None:
            return None
        if not (widget is content or content.isAncestorOf(widget)):
            return None
        current = widget
        while current is not None and current is not content:
            if isinstance(current, QComboBox):
                return current
            if isinstance(current, QAbstractSpinBox):
                return current
            if isinstance(current, QAbstractSlider) and not isinstance(current, QScrollBar):
                return current
            current = current.parentWidget()
        return None

    @staticmethod
    def _combo_open(owner):
        if not isinstance(owner, QComboBox):
            return False
        try:
            view = owner.view()
            return view is not None and view.isVisible()
        except RuntimeError:
            return False
