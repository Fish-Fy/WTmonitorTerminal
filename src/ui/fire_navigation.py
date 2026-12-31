"""Connect the desktop map to local navigation. Never send input to the game."""
import math
import weakref
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QColor, QFont
from PySide6.QtWidgets import QLabel, QGraphicsItem, QGraphicsSimpleTextItem

from ..agent.fire_navigation import FirePrefs, Navigation, KINDS, NUMBER_KEYS
from ..agent.fire_control_guidance import nearest_runway
from ..i18n import tr


class FireController:
    def __init__(self, view):
        self.view = weakref.proxy(view)
        prefs = getattr(getattr(view.win, "ui_prefs", None), "fire", None)
        self.nav = Navigation(prefs or FirePrefs())
        self.toast = None

    def _make_toast(self):
        self.toast = QLabel(self.view.viewport())
        self.toast.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.toast.setStyleSheet("background:rgba(14,22,32,226); color:#ffdc79;"
                                 "padding:5px 10px; border-radius:5px; font-weight:bold;")
        self.toast.hide()
        self.timer = QTimer(self.toast, singleShot=True, interval=2200)
        self.timer.timeout.connect(self.toast.hide)

    def note(self, text):
        if self.toast is None:
            self._make_toast()
        self.toast.setText(text)
        self.toast.adjustSize()
        self.toast.move(max(0, (self.view.viewport().width()-self.toast.width())//2), 45)
        self.toast.show()
        self.toast.raise_()
        self.timer.start()

    def available(self):
        v = self.view
        return (v._bomb_guidance_live() and v._player_obj is not None
                and v._player_obj.type == "aircraft" and getattr(v.win, "map_view", v) == v)

    def frame(self, sample):
        v, nav = self.view, self.nav
        if not self.available():
            nav.lost_at = None
            return
        player = v._player_obj
        scale = v._metres_per_pixel()
        mx, my = scale or (1, 1)
        nav.observe(v._last_objs, (player.x, player.y), (mx*v._img_w, my*v._img_h),
                    scale is not None, v._course_heading_deg() if nav.prefs.order == "heading" else None)
        if sample and nav.tick(monotonic()):
            self.apply()
        elif nav.selected and nav.selected[0] == "zone" and nav.target():
            v._bomb_target = nav.target().point
        if nav.prefs.numbers:
            for (kind, number), target in nav.live.items():
                label = QGraphicsSimpleTextItem(f"  #{number}")
                label.setFont(QFont("Arial", 10, QFont.Bold))
                label.setFlag(QGraphicsItem.ItemIgnoresTransformations)
                color = "#68daff" if kind == "friend" else "#ff9983"
                label.setBrush(QColor("#ffdf54" if nav.selected == (kind, number) else color))
                x, y = target.point
                label.setPos(x*v._img_w, y*v._img_h)
                label.setZValue(44)
                label.setAcceptedMouseButtons(Qt.NoButton)
                v._scene.addItem(label)
                v._obj_items.append(label)

    def apply(self, *, point=None, announce=True):
        v, nav = self.view, self.nav
        target = nav.target()
        if target is None:
            v._remove_bomb_target()
            if nav.waiting in ("manual_home", "home"):
                self.note(tr("等待友方机场"))
            elif nav.waiting:
                self.note(tr("等待攻击目标"))
            else:
                self.note(tr("火控点已清除"))
            return
        v._place_bomb_target(*(point or target.point), target.kind == "zone")
        if announce and target.kind in KINDS:
            name = tr(KINDS[target.kind])
            count = sum(k[0] == target.kind for k in nav.live)
            text = f"{name} #{nav.selected[1]} · " + tr("可选 {0}", count)
            if nav.calibrated:
                text += " · " + v._format_distance(nav.distance(target))
            self.note(text)

    def command(self, action):
        nav, v = self.nav, self.view
        if action == "pause":
            nav.paused = not nav.paused
            self.note(tr("自动切换已暂停") if nav.paused else tr("自动切换已恢复"))
            return
        if action == "clear" and (not self.available() or nav.position is None):
            v.clear_bomb_target()
            self.note(tr("火控点已清除"))
            return
        if not self.available() or nav.position is None:
            self.note(tr("等待实时飞机位置"))
            return
        if action == "clear":
            nav.cancel(manual=True)
            self.apply()
        elif action == "cursor":
            pos = v.viewport().mapFromGlobal(QCursor.pos())
            if v.window().isMinimized() or not v.viewport().rect().contains(pos):
                self.note(tr("请将鼠标移到终端地图上"))
                return
            v._set_bomb_target_at(pos, exact=True)
        elif nav.switch(action):
            self.apply()
        else:
            kind = NUMBER_KEYS[action][0] if action in NUMBER_KEYS else action
            self.note(tr("没有可选的{0}", tr(KINDS.get(kind, "同类目标"))))

    def precise(self, x, y):
        if 0 <= x <= 1 and 0 <= y <= 1 and self.nav.position is not None:
            self.nav.custom((x, y))
            self.apply()

    def runway(self, x, y, radius):
        v, nav = self.view, self.nav
        size = v._img_w, v._img_h
        def gap(point):
            return math.hypot((point[0]-x)*size[0], (point[1]-y)*size[1])
        matches = [(gap(t.closest((x, y), size)), key) for key, t in nav.live.items() if t.segment]
        if not matches or min(matches)[0] > radius:
            return False
        nav.choose(min(matches)[1])
        target = nav.target()
        point = target.closest((x, y), size) if target.kind == "friend" else target.point
        self.apply(point=point)
        return True

    def manual_point(self, x, y, attached):
        nav = self.nav
        if nav.position is None or not self.available():
            return False
        if attached:
            for key, target in nav.live.items():
                if target.kind == "zone" and math.dist(target.point, (x, y)) < .0005:
                    nav.choose(key)
                    self.apply()
                    return True
            return False
        v = self.view
        w, h = v._img_w, v._img_h
        match = nearest_runway((x*w, y*h), v._last_objs, w, h)
        if match:
            start, end, _ = match
            for key, target in nav.live.items():
                if target.kind == "friend" and math.dist(target.segment, (
                        start[0]/w, start[1]/h, end[0]/w, end[1]/h)) < 1e-8:
                    nav.choose(key)
                    self.apply(point=(x, y), announce=False)
                    return True
        nav.custom((x, y))
        self.apply()
        return True

    def allow_approach(self):
        return not self.nav.selected or self.nav.selected[0] == "friend"
