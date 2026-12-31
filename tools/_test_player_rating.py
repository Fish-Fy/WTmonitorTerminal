"""联网评分自测：评级换算、响应分类、后台查询与名单显示（不联网，用 httpx.MockTransport）。"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from src.agent import player_rating as pr
from src.agent.roster import Roster
from src.config import load_config
from src.ui.roster_panel import RosterPanel

PROFILES = {
    "Alpha": "Outstanding player", "Bravo": "Excellent player", "Charlie": "Good player",
    "Delta": "Above average player", "Echo": "Average player", "Foxtrot": "Bad player",
    "Golf": "Terrible player", "Me": "Good player",
}


def profile(nick: str, rank: str) -> dict:
    mode = {"kpd": 61.5, "winrate": 52.25, "mission": 1234}
    return {"stats": {"nick": nick, "rank": rank, "last_stat": "2026-11-20 09:10:50",
                      "a": {"kpd": 0, "winrate": 0, "mission": 0}, "r": mode, "s": mode}}


class FakeThunderSkill:
    def __init__(self):
        self.calls: list[str] = []
        self.flaky: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        raw = request.url.raw_path.decode("ascii").split("/stat/")[1].split("/export")[0]
        nick = request.url.path.split("/stat/")[1].split("/export")[0]
        self.calls.append(raw)
        if nick in self.flaky:
            self.flaky.discard(nick)
            return httpx.Response(503, headers={"content-type": "text/html"}, text="Just a moment...")
        rank = PROFILES.get(nick)
        if rank is None:
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json=profile(nick, rank))


def wait_until(app, predicate, timeout_ms: int = 5000) -> bool:
    for _ in range(timeout_ms // 20):
        app.processEvents()
        if predicate():
            return True
        QTest.qWait(20)
    return predicate()


def check_pure() -> None:
    expected = {"Outstanding player": "S", "Excellent player": "S", "Good player": "A",
                "Above average player": "A", "Average player": "B", "Bad player": "C",
                "Terrible player": "C", "Mystery player": ""}
    for rank, grade in expected.items():
        assert pr.grade_for_rank(rank) == grade, (rank, pr.grade_for_rank(rank))
    assert pr.lookup_nick("[ABC] Alpha") == "Alpha"
    assert pr.lookup_nick("^XYZ^ Bravo") == "Bravo"
    ok, pause = pr.classify_response("Alpha", httpx.Response(200, json=profile("Alpha", "Good player")))
    assert ok.state == "ok" and ok.grade == "A" and pause == 0 and ok.badge == "A", ok
    assert [m[0] for m in ok.modes] == ["历史", "全真"], ok.modes      # 0 场的模式不显示
    missing, pause = pr.classify_response("Nobody", httpx.Response(404))
    assert missing.state == "missing" and missing.badge == "—" and pause == 0
    blocked, pause = pr.classify_response("X", httpx.Response(403, headers={"content-type": "text/html"}))
    assert blocked is None and pause == pr.BLOCK_PAUSE
    challenge, pause = pr.classify_response("X", httpx.Response(200, headers={"content-type": "text/html"}, text="<html>"))
    assert challenge is None and pause == pr.BLOCK_PAUSE
    broken, _ = pr.classify_response("X", httpx.Response(200, json={"oops": 1}))
    assert broken.state == "error" and broken.badge == "!"
    tip = pr.rating_tooltip(ok)
    assert "A" in tip and "61.5%" in tip and "2026-11-20" in tip, tip
    print("评级换算与响应分类: OK")


def check_service(app) -> None:
    fake = FakeThunderSkill()
    fake.flaky.add("Charlie")                         # 第一次 503，第二次成功
    service = pr.PlayerRatingService(transport=httpx.MockTransport(fake), interval=0.0)
    with patch.object(pr, "BLOCK_PAUSE", 0.05), patch.object(pr, "RETRY_DELAY", 0.05):
        service.start()
        rated = []
        service.rated.connect(lambda gen, key, rating: rated.append((gen, key, rating)))
        added = service.request(["[ABC] Alpha", "Bravo", "alpha", "Charlie", "Nobody", "Name With Space"])
        assert added == 5, added                        # alpha 与 [ABC] Alpha 是同一人
        assert wait_until(app, lambda: service.progress()[0] == 5), service.progress()
        assert service.rating("Alpha").grade == "S"
        assert service.rating("Bravo").grade == "S"
        assert service.rating("Charlie").grade == "A", service.rating("Charlie")
        assert service.rating("Nobody").state == "missing"
        assert fake.calls.count("Alpha") == 1 and fake.calls.count("Charlie") == 2, fake.calls
        assert "Name%20With%20Space" in fake.calls, fake.calls      # 昵称做了 URL 编码
        assert service.request(["Alpha", "Bravo"]) == 0             # 本局查过的不再查
        old_generation = service.generation
        service.reset()                                            # 换局：结果作废
        assert service.rating("Alpha") is None and service.progress() == (0, 0)
        assert service.request(["Alpha"]) == 1
        assert wait_until(app, lambda: service.progress()[0] == 1)
        assert fake.calls.count("Alpha") == 2, fake.calls           # 不跨局缓存
        assert all(gen in (old_generation, service.generation) for gen, _key, _r in rated)
        service.stop()
        assert service.wait(3000)
    print("后台查询、去重、重试与换局: OK")


def check_panel(app) -> None:
    roster = Roster("Me")
    for i, line in enumerate(["Alpha (豹 2A7V) 击毁了 Golf (T-80BVM)",
                              "Golf (T-80BVM) 击毁了 Me (ZTZ99A)"], 1):
        roster.absorb_line(line, float(i))
    ratings = {"alpha": pr.PlayerRating("Alpha", "ok", "S", "Outstanding player"),
               "golf": pr.PlayerRating("Golf", "missing", detail="ThunderSkill 未收录")}
    panel = RosterPanel()
    panel.resize(420, 500)
    panel.set_roster(roster, "Me")
    panel.show()

    def names() -> list[str]:
        out = []
        for i in range(panel.tree.topLevelItemCount()):
            group = panel.tree.topLevelItem(i)
            out.extend(group.child(j).text(0) for j in range(group.childCount()))
        return out

    assert all("[" not in name for name in names()), names()       # 默认关闭：不显示
    panel.set_online_rating(True, lambda display: ratings.get(display.lower()))
    shown = names()
    print("开启后的名单:", shown)
    assert "Alpha [S]" in shown and "Golf [—]" in shown and "Me" in shown, shown
    me_row = next(panel.tree.topLevelItem(i).child(j) for i in range(panel.tree.topLevelItemCount())
                  for j in range(panel.tree.topLevelItem(i).childCount())
                  if panel.tree.topLevelItem(i).child(j).text(0) == "Me")
    assert "查询中" in me_row.toolTip(0), me_row.toolTip(0)
    panel.set_online_rating(False)
    assert all("[" not in name for name in names()), names()
    print("名单显示: OK")


def check_main_window(app) -> None:
    from src.ui.main_window import MainWindow

    fake = FakeThunderSkill()

    class OfflineService(pr.PlayerRatingService):
        def __init__(self, parent=None, **kwargs):
            kwargs.update(transport=httpx.MockTransport(fake), interval=0.0)
            super().__init__(parent, **kwargs)

    tmp = tempfile.mkdtemp(prefix="wtm-rating-")
    cfg = load_config(ROOT / "config.yaml")
    cfg = replace(cfg, data_dir=tmp, config_blk_path="",
                  identity=replace(cfg.identity, my_nick="Me"))
    with patch("src.ui.main_window.Poller.start"), patch("src.ui.main_window.PlayerRatingService", OfflineService):
        win = MainWindow(cfg, root=ROOT)
    win.show()
    app.processEvents()
    assert not win.ui_prefs.online_rating and not win.roster_panel.rating_chk.isChecked()
    win.roster.absorb_line("Alpha (豹 2A7V) 击毁了 Golf (T-80BVM)", 1.0)
    win.roster.absorb_line("Bravo (T-90M) 击毁了 Alpha (豹 2A7V)", 2.0)
    win._roster_dirty = True
    win._tick_roster()
    assert not fake.calls, fake.calls                                # 未开启时不联网
    win.roster_panel.rating_chk.click()
    assert win.ui_prefs.online_rating
    assert not fake.calls and not win._rating_request_names()  # 离线不查询
    win._online = win._ticket_battle_active = True
    win._tick_roster()
    assert wait_until(app, lambda: win._ratings.progress() == (4, 4) and
                      "4/4" in win.roster_panel.rating_status.text()), win._ratings.progress()
    win._tick_roster()
    texts = [win.roster_panel.tree.topLevelItem(i).child(j).text(0)
             for i in range(win.roster_panel.tree.topLevelItemCount())
             for j in range(win.roster_panel.tree.topLevelItem(i).childCount())]
    print("主窗口名单:", texts, "|", win.roster_panel.rating_status.text())
    assert "Alpha [S]" in texts and "Bravo [S]" in texts and "Golf [C]" in texts and "Me [A]" in texts, texts
    win._fresh_roster(new_battle=True)
    assert win._ratings.progress() == (0, 0)
    # 不缓存：数据目录里除了开关外不应出现任何昵称或评级。
    saved = json.loads(Path(tmp, "ui_state.json").read_text(encoding="utf-8")) if Path(tmp, "ui_state.json").exists() else {}
    dumped = "".join(path.read_text(encoding="utf-8", errors="ignore") for path in Path(tmp).rglob("*") if path.is_file())
    assert "Alpha" not in dumped and "Outstanding" not in dumped, "评分结果不应写入磁盘"
    print("保存的开关:", saved.get("_flags", {}).get("online_rating"))
    win.close()
    assert wait_until(app, lambda: not win._ratings.isRunning(), 8000)
    print("主窗口接线: OK")


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    check_pure()
    check_service(app)
    check_panel(app)
    check_main_window(app)
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
