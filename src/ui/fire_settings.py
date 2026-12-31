"""Map settings and optional one-chord bindings."""
from PySide6.QtCore import Qt, QEvent
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFormLayout, QLineEdit, QLabel, QPushButton, QHBoxLayout,
                               QScrollArea, QTabWidget, QVBoxLayout, QWidget)

from ..i18n import tr
from ..agent.fire_navigation import ATTACKS, ORDERS, HOMES, DEFAULT_KEYS, EXTRA_KEYS, NUMBER_KEYS
from .fire_hotkeys import action_name, key_spec


class ChordEdit(QLineEdit):
    """QKeySequenceEdit drops KeypadModifier. Capture the original combination."""
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setPlaceholderText(tr("未绑定"))

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and event.key() not in (
                Qt.Key_Escape, Qt.Key_Tab, Qt.Key_Backtab):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Escape, Qt.Key_Tab, Qt.Key_Backtab):
            return super().keyPressEvent(event)
        event.accept()
        if not event.isAutoRepeat() and event.key() not in (
                Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Control, Qt.Key_Meta, Qt.Key_AltGr, Qt.Key_unknown):
            self.setKeySequence(QKeySequence(event.keyCombination()))

    def keySequence(self):
        return QKeySequence.fromString(self.text(), QKeySequence.PortableText)

    def setKeySequence(self, sequence):
        self.setText(sequence.toString(QKeySequence.PortableText))


class KeyDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle(tr("火控快捷键"))
        self.resize(465, 335)
        self.edits = {}
        self.prefs = window.ui_prefs.fire
        layout = QVBoxLayout(self)
        hint = QLabel(tr("点击输入框后按组合键，清空可解绑。请避开游戏常用键。主键盘与数字小键盘可分别绑定。"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        tabs = QTabWidget()
        tabs.tabBar().setObjectName("workspaceTabs")
        layout.addWidget(tabs)
        for name, keys in ((tr("常用"), DEFAULT_KEYS), (tr("进阶"), EXTRA_KEYS),
                           (tr("指定编号"), NUMBER_KEYS)):
            area = QScrollArea()
            area.setWidgetResizable(True)
            body = QWidget()
            form = QFormLayout(body)
            for action in keys:
                edit = ChordEdit()
                edit.setKeySequence(QKeySequence(self.prefs.keys.get(action, "")))
                self.edits[action] = edit
                row = QHBoxLayout()
                row.addWidget(edit)
                clear = QPushButton(tr("清空"))
                clear.setAutoDefault(False)
                clear.clicked.connect(edit.clear)
                row.addWidget(clear)
                edit.setAccessibleName(action_name(action))
                form.addRow(action_name(action), row)
            area.setWidget(body)
            tabs.addTab(area, name)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel |
                                   QDialogButtonBox.RestoreDefaults)
        buttons.button(QDialogButtonBox.RestoreDefaults).setText(tr("恢复默认"))
        buttons.button(QDialogButtonBox.Ok).setText(tr("确定"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("取消"))
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.restore)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def restore(self):
        for action, edit in self.edits.items():
            edit.setKeySequence(QKeySequence(DEFAULT_KEYS.get(action, "")))
        self.error.clear()

    def accept(self):
        keys, seen = {}, {}
        for action, edit in self.edits.items():
            text = edit.keySequence().toString(QKeySequence.PortableText)
            if text:
                try:
                    spec = key_spec(text)
                except ValueError:
                    self.error.setText(tr("不支持此按键 {0}", text))
                    return
                if spec in seen:
                    self.error.setText(tr("{0} 重复绑定至 {1} 和 {2}", text, action_name(seen[spec]),
                                          action_name(action)))
                    return
                seen[spec] = action
            if text or action in DEFAULT_KEYS:
                keys[action] = text
        self.prefs.keys = keys
        super().accept()


def add_fire_settings(page, layout):
    window = page.win
    p = window.ui_prefs.fire
    manager = window.fire_hotkeys
    group = page._group(layout, tr("火控 · 自动导航"),
                        tr("仅控制终端标记。Shift + 中键可精确选点。到达距离按水平距离计算。"))

    def save(name, value):
        setattr(p, name, value)
        window._save_ui_prefs()
        if name == "hotkeys":
            manager.apply()

    def check(name, label):
        page._check(group, "fire_"+name, tr(label), lambda: getattr(p, name),
                    lambda value: save(name, value))

    def distance(name, label):
        spin = QDoubleSpinBox()
        spin.setRange(.1, 50)
        spin.setDecimals(1)
        spin.setSingleStep(.1)
        spin.setSuffix(" km")
        spin.setKeyboardTracking(False)
        spin.setValue(getattr(p, name))
        spin.valueChanged.connect(lambda v: save(name, v))
        page._field(group, tr(label), spin)

    def combo(name, label, choices):
        editor = QComboBox()
        for key, text in choices.items():
            editor.addItem(tr(text), key)
        editor.setCurrentIndex(editor.findData(getattr(p, name)))
        editor.currentIndexChanged.connect(lambda _: save(name, editor.currentData()))
        page._field(group, tr(label), editor)

    check("cancel", "靠近攻击目标自动取消火控点")
    distance("cancel_km", "取消距离")
    check("return_home", "自动取消后选择友方机场")
    combo("home", "返航机场", HOMES)
    check("outbound", "靠近返航机场自动选择攻击目标")
    distance("arrival_km", "切换距离")
    combo("attack", "目标类型", ATTACKS)
    combo("order", "选择方式", ORDERS)
    check("replace", "攻击目标消失后自动更换")
    check("manual_return", "手动取消攻击目标时也返航")
    check("numbers", "显示战区和机场编号")
    group = page._group(layout, tr("火控 · 快捷键"),
                        tr("开启后在其他程序中也生效。按一次选最近，再按切换同类目标。"))
    check("hotkeys", "启用全局快捷键")
    button = QPushButton(tr("设置快捷键…"))
    group.addWidget(button)
    status = QLabel(manager.status)
    status.setWordWrap(True)
    status.setProperty("muted", True)
    manager.changed.connect(status.setText)
    group.addWidget(status)

    def edit():
        manager.stop()
        dialog = KeyDialog(window)
        try:
            if dialog.exec():
                window._save_ui_prefs()
        finally:
            dialog.deleteLater()
            manager.apply()
    button.clicked.connect(edit)
