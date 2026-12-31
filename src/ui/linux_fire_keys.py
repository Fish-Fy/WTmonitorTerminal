"""Optional Linux integrations. No imports from X11 or D-Bus on the default path."""
import asyncio
import logging
import threading
import uuid

from PySide6.QtCore import QSocketNotifier
from .fire_hotkeys import action_name, key_spec
from ..i18n import tr

LOG = logging.getLogger(__name__)


class XBindings:
    def __init__(self, activate, report):
        from Xlib import display
        self.display = display.Display()
        self.root = self.display.screen().root
        self.activate, self.report = activate, report
        self.bound = {}
        self.released = {}
        self.notifier = QSocketNotifier(self.display.fileno(), QSocketNotifier.Read)
        self.notifier.activated.connect(self.read)

    def bind(self, keys):
        from Xlib import X, XK, error
        locks = (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)
        for action, text in keys.items():
            _, _, mods, sym, _ = key_spec(text)
            code = self.display.keysym_to_keycode(XK.string_to_keysym(sym))
            if not code or (code, mods) in self.bound:
                continue
            failed = error.CatchError()
            for lock in locks:
                self.root.grab_key(code, mods | lock, False, X.GrabModeAsync, X.GrabModeAsync,
                                   onerror=failed)
            self.display.sync()
            if failed.get_error():
                for lock in locks:
                    self.root.ungrab_key(code, mods | lock)
            else:
                self.bound[code, mods] = action
        self.display.flush()
        return set(self.bound.values())

    def read(self, *args):
        from Xlib import X
        try:
            while self.display.pending_events():
                event = self.display.next_event()
                if event.type == X.KeyRelease:
                    self.released[event.detail] = event.time
                elif event.type == X.KeyPress:
                    key = event.detail, event.state & (X.ShiftMask | X.ControlMask | X.Mod1Mask | X.Mod4Mask)
                    # Traditional X repeat is a release/press pair at the same timestamp.
                    if key in self.bound and self.released.get(event.detail) != event.time:
                        self.activate(self.bound[key])
        except Exception:
            self.notifier.setEnabled(False)
            self.report(set(), tr("系统快捷键不可用"))

    def close(self):
        self.notifier.setEnabled(False)
        self.notifier.deleteLater()
        self.display.close()  # releases all passive grabs owned by this connection


class PortalBindings:
    """Private session bus connection. All callbacks cross to Qt through queued signals."""
    def __init__(self, keys, activate, report):
        self.activate, self.report = activate, report
        self.keys = keys.copy()
        self.closed = threading.Event()
        self.loop = self.task = None
        threading.Thread(target=self.run, name="fire-portal", daemon=True).start()

    def close(self):
        self.closed.set()
        if self.loop and self.task and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.task.cancel)

    def run(self):
        try:
            asyncio.run(self.session())
        except asyncio.CancelledError:
            pass
        except ImportError:
            if not self.closed.is_set():
                self.report(set(), tr("未安装 {0}", "dbus-next"))
        except Exception:
            LOG.info("Shortcut portal unavailable", exc_info=True)
            if not self.closed.is_set():
                self.report(set(), tr("系统快捷键不可用"))

    async def session(self):
        from dbus_next import Message, MessageType, Variant
        from dbus_next.aio import MessageBus
        self.loop, self.task = asyncio.get_running_loop(), asyncio.current_task()
        if self.closed.is_set():
            return
        bus = await asyncio.wait_for(MessageBus().connect(), 5)
        service = "org.freedesktop.portal.Desktop"
        path = "/org/freedesktop/portal/desktop"
        interface = "org.freedesktop.portal.GlobalShortcuts"
        session = None
        replies = {}
        held = set()
        stopped = asyncio.Event()

        def update(shortcuts):
            labels = [action_name(key) + " " + props["trigger_description"].value
                      for key, props in shortcuts if key in self.keys and "trigger_description" in props]
            self.report({key for key, _ in shortcuts if key in self.keys}, ", ".join(labels))

        def receive(msg):
            if msg.message_type != MessageType.SIGNAL or self.closed.is_set():
                return
            if msg.interface == "org.freedesktop.portal.Request" and msg.member == "Response":
                pending = replies.get(msg.path)
                if pending and not pending.done():
                    pending.set_result(msg.body)
            elif msg.interface == "org.freedesktop.portal.Session" and msg.path == session and msg.member == "Closed":
                stopped.set()
            elif msg.interface == interface and msg.body and msg.body[0] == session:
                key = msg.body[1]
                if msg.member == "ShortcutsChanged":
                    update(key)
                elif msg.member == "Activated" and key in self.keys and key not in held:
                    held.add(key)
                    self.activate(key)
                elif msg.member == "Deactivated":
                    held.discard(key)

        async def call(message):
            answer = await asyncio.wait_for(bus.call(message), 8)
            if answer.message_type == MessageType.ERROR:
                raise RuntimeError(answer.error_name)
            return answer.body

        async def request(method, signature, args, options):
            token = "wt" + uuid.uuid4().hex
            options["handle_token"] = Variant("s", token)
            sender = bus.unique_name.lstrip(":").replace(".", "_")
            expected = f"{path}/request/{sender}/{token}"
            future = replies[expected] = self.loop.create_future()
            handle, = await call(Message(destination=service, path=path, interface=interface,
                                         member=method, signature=signature, body=args+[options]))
            replies[handle] = future
            result, values = await asyncio.wait_for(future, 120)
            if result:
                raise RuntimeError("Portal request declined")
            return values

        try:
            bus.add_message_handler(receive)
            await call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                               interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                               body=[f"type='signal',sender='{service}',path_namespace='{path}'"]))
            created = await request("CreateSession", "a{sv}", [],
                                    {"session_handle_token": Variant("s", "wt"+uuid.uuid4().hex)})
            session = created["session_handle"].value
            bindings = [[key, {"description": Variant("s", action_name(key)),
                               "preferred_trigger": Variant("s", key_spec(text)[4])}]
                        for key, text in self.keys.items()]
            result = await request("BindShortcuts", "oa(sa{sv})sa{sv}", [session, bindings, ""], {})
            update(result["shortcuts"].value)
            await stopped.wait()
            self.report(set(), tr("系统快捷键不可用"))
        finally:
            bus.disconnect()
