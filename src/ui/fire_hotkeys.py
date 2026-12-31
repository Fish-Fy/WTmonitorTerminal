"""Optional system shortcuts. Import platform dependencies only when enabled."""
from __future__ import annotations

import logging
import os
import sys
from PySide6.QtCore import QObject, Qt, Signal, QAbstractNativeEventFilter
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication

from ..i18n import tr
from ..agent.fire_navigation import KINDS, EXTRA_KEYS, NUMBER_KEYS

LOG = logging.getLogger(__name__)


def action_name(action):
    if action in KINDS:
        return tr("选择或切换{0}", tr(KINDS[action]))
    if action in NUMBER_KEYS:
        kind, i = NUMBER_KEYS[action]
        return f"{tr(KINDS[kind])} #{i}"
    return tr(EXTRA_KEYS.get(action, "清除火控点"))


# Portable key, Windows virtual key and XKB symbol. Never silently drop Num.
SPECIAL = {
    Qt.Key_Left: (37, "Left"), Qt.Key_Right: (39, "Right"),
    Qt.Key_Up: (38, "Up"), Qt.Key_Down: (40, "Down"),
    Qt.Key_Home: (36, "Home"), Qt.Key_End: (35, "End"),
    Qt.Key_PageUp: (33, "Prior"), Qt.Key_PageDown: (34, "Next"),
    Qt.Key_Insert: (45, "Insert"), Qt.Key_Delete: (46, "Delete"),
    Qt.Key_Space: (32, "space"), Qt.Key_Backspace: (8, "BackSpace"),
    Qt.Key_Return: (13, "Return"), Qt.Key_Tab: (9, "Tab"),
    Qt.Key_Minus: (189, "minus"), Qt.Key_Equal: (187, "equal"),
    Qt.Key_BracketLeft: (219, "bracketleft"), Qt.Key_BracketRight: (221, "bracketright"),
    Qt.Key_Comma: (188, "comma"), Qt.Key_Period: (190, "period"),
    Qt.Key_Slash: (191, "slash"), Qt.Key_Backslash: (220, "backslash"),
}
KEYPAD = {Qt.Key_Plus: (107, "KP_Add"), Qt.Key_Minus: (109, "KP_Subtract"),
          Qt.Key_Asterisk: (106, "KP_Multiply"), Qt.Key_Slash: (111, "KP_Divide"),
          Qt.Key_Period: (110, "KP_Decimal")}


def key_spec(text):
    seq = QKeySequence.fromString(text, QKeySequence.PortableText)
    if seq.count() != 1:
        raise ValueError(text)
    key, mods = seq[0].key(), seq[0].keyboardModifiers()
    pad = bool(mods & Qt.KeypadModifier)
    if Qt.Key_0 <= key <= Qt.Key_9:
        vk, sym = (int(key)+48, "KP_"+chr(key)) if pad else (int(key), chr(key))
    elif pad:
        if key not in KEYPAD:
            raise ValueError(text)
        vk, sym = KEYPAD[key]
    elif Qt.Key_A <= key <= Qt.Key_Z:
        vk, sym = int(key), chr(key).lower()
    elif Qt.Key_F1 <= key <= Qt.Key_F24 and key != Qt.Key_F12:
        vk, sym = 112+key-Qt.Key_F1, f"F{1+key-Qt.Key_F1}"
    elif key in SPECIAL:
        vk, sym = SPECIAL[key]
    else:
        raise ValueError(text)
    flags = [(Qt.ControlModifier, 2, 4, "CTRL"), (Qt.AltModifier, 1, 8, "ALT"),
             (Qt.ShiftModifier, 4, 1, "SHIFT"), (Qt.MetaModifier, 8, 64, "LOGO")]
    active = [(win, x, name) for mod, win, x, name in flags if mods & mod]
    if mods & Qt.GroupSwitchModifier:
        raise ValueError(text)
    return (sum(a[0] for a in active), vk, sum(a[1] for a in active), sym,
            "+".join([a[2] for a in active]+[sym]))


def platform_backend(platform, qt, session):
    if platform == "win32" and qt == "windows":
        return "windows"
    if platform.startswith("linux"):
        if qt.startswith("wayland") or (qt == "xcb" and session == "wayland"):
            return "portal"
        if qt == "xcb":
            return "x11"
    return "local"


class WindowsBindings(QAbstractNativeEventFilter):
    def __init__(self, activate):
        super().__init__()
        import ctypes
        from ctypes import wintypes
        self.msg = wintypes.MSG
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.activate = activate
        self.bound = {}
        QApplication.instance().installNativeEventFilter(self)

    def bind(self, keys):
        for token, (action, text) in enumerate(keys.items(), 0x5740):
            mods, vk, *_ = key_spec(text)
            if self.user.RegisterHotKey(None, token, mods | 0x4000, vk):
                self.bound[token] = action
        return set(self.bound.values())

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            event = self.msg.from_address(int(message))
            if event.message == 0x312 and event.wParam in self.bound:
                self.activate(self.bound[event.wParam])
                return True, 0
        return False, 0

    def close(self):
        QApplication.instance().removeNativeEventFilter(self)
        for token in self.bound:
            self.user.UnregisterHotKey(None, token)
        self.bound.clear()


class FireHotkeys(QObject):
    changed = Signal(str)
    activated = Signal(int, str)
    report = Signal(int, object, str)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.backend = None
        self.locals = []
        self.generation = 0
        self.status = ""
        self.activated.connect(self._dispatch, Qt.QueuedConnection)
        self.report.connect(self._report, Qt.QueuedConnection)

    def _dispatch(self, generation, action):
        if generation == self.generation and not QApplication.activeModalWidget():
            self.window.map_view.fire.command(action)

    def _status(self, text):
        self.status = text
        self.changed.emit(text)

    def stop(self):
        self.generation += 1
        if self.backend:
            try:
                self.backend.close()
            except Exception:
                LOG.exception("Fire shortcut cleanup")
            self.backend = None
        for shortcut in self.locals:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self.locals.clear()

    def apply(self):
        self.stop()
        p = self.window.ui_prefs.fire
        if not p.hotkeys:
            self._status(tr("全局快捷键已关闭"))
            return
        self.keys = {}
        invalid = []
        seen = set()
        for action, text in p.keys.items():
            if not text:
                continue
            try:
                spec = key_spec(text)
                if spec in seen:
                    raise ValueError()
                self.keys[action] = text
                seen.add(spec)
            except (ValueError, TypeError, OverflowError):
                invalid.append(text)
        self.invalid = invalid
        if not self.keys:
            self._status(tr("没有有效的快捷键"))
            return
        gen = self.generation
        def activate(key):
            self.activated.emit(gen, key)
        def report(bound, message):
            self.report.emit(gen, bound, message)
        mode = platform_backend(sys.platform, QApplication.platformName(), os.getenv("XDG_SESSION_TYPE"))
        try:
            if mode == "windows":
                self.backend = WindowsBindings(activate)
            elif mode == "x11":
                from .linux_fire_keys import XBindings
                self.backend = XBindings(activate, report)
            elif mode == "portal":
                from .linux_fire_keys import PortalBindings
                self._status(tr("等待桌面授权快捷键"))
                self.backend = PortalBindings(self.keys, activate, report)
                return
            if self.backend:
                self._report(gen, self.backend.bind(self.keys), "")
                return
        except ImportError:
            LOG.info("Optional shortcut dependency missing", exc_info=True)
            self._report(gen, set(), tr("未安装 {0}", "python-xlib") if mode == "x11"
                         else tr("系统快捷键不可用"))
            return
        except Exception:
            LOG.exception("Global fire shortcuts unavailable")
        self._report(gen, set(), tr("系统快捷键不可用"))

    def _report(self, generation, bound, message):
        if generation != self.generation:
            return
        for shortcut in self.locals:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self.locals.clear()
        if not bound:
            self.stop()
        gen = self.generation
        local = []
        for action, text in self.keys.items():
            if action in bound:
                continue
            shortcut = QShortcut(QKeySequence(text), self.window)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(lambda a=action: self._dispatch(gen, a))
            self.locals.append(shortcut)
            local.append(text)
        notes = [tr("全局已注册 {0}/{1}", len(bound), len(self.keys)), message]
        if local:
            notes.append(tr("仅窗口内可用（被占用或不受支持） {0}", ", ".join(local)))
        if self.invalid:
            notes.append(tr("无效或重复 {0}", ", ".join(self.invalid)))
        self._status(" · ".join(filter(None, notes)))
