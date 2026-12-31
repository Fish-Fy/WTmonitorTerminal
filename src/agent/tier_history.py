"""本地个人分房估算。只保存本人载具、最高 BR 区间和交战去重摘要。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .roster import Roster, player_key
from .squad_tier import player_br, tier_for_gap, UNKNOWN, MODES
from .vehicle_nations import vehicle_nation
from .replay_modes import replay_modes, matched_mode

TIERS = ("大班长", "小班长", "小壮丁", "大壮丁")
Span = tuple[float, float] | None


def maximum(*spans: Span) -> Span:
    known = [s for s in spans if s]
    return (max(s[0] for s in known), max(s[1] for s in known)) if known else None


def bracket(mine: Span, others: Span) -> str:
    if not mine or not others:
        return UNKNOWN

    def step(br):
        return round(br * 3)

    def tier(gap):
        return TIERS[max(0, min(3, gap))]

    best = tier(step(others[0]) - step(mine[1]))
    worst = tier(step(others[1]) - step(mine[0]))
    return best if best == worst else UNKNOWN


def team_weights(roster, names) -> str:
    """每人按最高已识别 BR 计一次，无法唯一确定的放在问号下。"""
    counts = Counter()
    mode = roster.br_mode
    for name in set(names):
        span = player_br(roster.used_vehicles(name), roster.hud_lang, mode)
        counts[span[0] if span and span[0] == span[1] else None] += 1
    parts = [f"{br:.1f}×{counts[br]}" for br in sorted((k for k in counts if k), reverse=True)]
    if counts[None]:
        parts.append(f"?×{counts[None]}")
    return "  ".join(parts)


@dataclass(frozen=True)
class Battle:
    stamp: str
    vehicles: tuple[str, ...]
    mine: Span
    others: Span
    source: str
    mode: str = ""
    evidence: str = ""
    profiles: dict = field(default_factory=dict, compare=False, repr=False)
    row_id: int | None = field(default=None, compare=False)

    @property
    def top(self):
        return maximum(self.mine, self.others)

    @property
    def tier(self):
        return bracket(self.mine, self.others)

    @property
    def group(self):
        if self.mine and self.others:
            best = tier_for_gap(self.others[0] - self.mine[1])
            if best == tier_for_gap(self.others[1] - self.mine[0]):
                return best
        return UNKNOWN

    @property
    def nation(self):
        nations = {vehicle_nation(v) for v in self.vehicles} - {None}
        return next(iter(nations)) if len(nations) == 1 else ""

    def merge(self, newer):
        # 旧库没有分模式数据，不能把旧的空战最高值合并进陆战。
        profiles = dict(newer.profiles)
        for mode, pair in self.profiles.items():
            profiles[mode] = tuple(maximum(a, b) for a, b in zip(pair, profiles[mode]))
        mode, evidence = newer.mode, newer.evidence
        if self.evidence == "manual" or (self.evidence == "replay" and evidence != "replay"):
            mode, evidence = self.mode, self.evidence
        elif self.mode.startswith("ground") and evidence == "estimate":
            mode = "ground_" + mode[-2:]
        return Battle(min(self.stamp, newer.stamp),
                      tuple(dict.fromkeys(self.vehicles + newer.vehicles)),
                      *profiles[mode], self.source, mode, evidence, profiles, self.row_id)


@dataclass
class Session:
    stamp: str = ""
    fingerprints: set[bytes] = field(default_factory=set)
    row: int | None = None
    owner: str = ""

    def observe(self, events, lines, stamp=None):
        if not self.stamp:
            self.stamp = stamp or datetime.now().isoformat(timespec="seconds")
        for event, line in zip(events, lines):
            if line and line.is_player_pair:
                # 时间与文案在缓冲重发、回放时稳定，游标 id 会变化。
                data = f"{event.time:g}|{event.msg}".encode()
                self.fingerprints.add(hashlib.blake2b(data, digest_size=12).digest())


_SCHEMA = """
CREATE TABLE IF NOT EXISTS battles (
    id INTEGER PRIMARY KEY, owner TEXT NOT NULL, stamp TEXT NOT NULL,
    vehicles TEXT NOT NULL, mine_lo REAL, mine_hi REAL, other_lo REAL, other_hi REAL,
    source TEXT NOT NULL, modes TEXT);
CREATE INDEX IF NOT EXISTS by_owner ON battles(owner,stamp);
CREATE TABLE IF NOT EXISTS signatures (
    owner TEXT NOT NULL, sig BLOB NOT NULL, battle INTEGER NOT NULL,
    PRIMARY KEY(owner, sig)) WITHOUT ROWID;
"""


def _decode(row):
    stamp, vehicles, lo, hi, low, high, source, raw, key = row
    info = json.loads(raw or "{}")
    profiles = {k: tuple(tuple(v) if v else None for v in pair)
                for k, pair in info.get("profiles", {}).items()}
    return Battle(stamp, tuple(json.loads(vehicles)), (lo, hi) if lo else None,
                  (low, high) if low else None, source, info.get("mode", ""), info.get("evidence", ""), profiles, key)


_FIELDS = "stamp,vehicles,mine_lo,mine_hi,other_lo,other_hi,source,modes"


def _schema(db):
    db.executescript(_SCHEMA)
    if "modes" not in {row[1] for row in db.execute("PRAGMA table_info(battles)")}:
        db.execute("ALTER TABLE battles ADD COLUMN modes TEXT")


def _metadata(mode, evidence, profiles):
    return json.dumps(dict(mode=mode, evidence=evidence, profiles=profiles), separators=(",", ":"))


class TierHistory:
    def __init__(self, data_root: Path):
        self.path = data_root / "tier_history.sqlite3"
        self.session = Session()

    def read(self, nick):
        if not self.path.exists() or not nick:
            return []
        with closing(sqlite3.connect(self.path, timeout=0.5)) as db:
            _schema(db)
            return [_decode(row) for row in db.execute(
                f"SELECT {_FIELDS},id FROM battles WHERE owner=? ORDER BY stamp DESC,id DESC",
                (player_key(nick),))]

    def reconcile(self, nick, folder):
        if not folder or not self.path.exists():
            return
        pending = [b for b in self.read(nick) if b.evidence == "estimate" and b.profiles]
        if not pending:
            return
        matches = replay_modes(folder)
        for battle in pending[:150]:
            mode = matched_mode(matches, battle.stamp, battle.mode)
            if mode:
                self.correct_mode(nick, battle.row_id, mode, evidence="replay")

    def correct_mode(self, nick, key, mode, *, evidence="manual"):
        if mode not in MODES:
            raise ValueError(mode)
        owner = player_key(nick)
        with closing(sqlite3.connect(self.path, timeout=0.5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT {_FIELDS},id FROM battles WHERE id=? AND owner=?", (key, owner)).fetchone()
            if not row:
                return False
            battle = _decode(row)
            if mode not in battle.profiles or (evidence == "replay" and battle.evidence != "estimate"):
                return False
            mine, others = battle.profiles[mode]
            db.execute("UPDATE battles SET mine_lo=?,mine_hi=?,other_lo=?,other_hi=?,modes=? WHERE id=? AND owner=?",
                       (*(mine or (None, None)), *(others or (None, None)),
                        _metadata(mode, evidence, battle.profiles), key, owner))
            return True

    def save(self, roster: Roster, source="live", evidence="estimate"):
        s = self.session
        owner = player_key(roster.my_nick)
        if not owner or not s.fingerprints:
            return False
        vehicles = tuple(sorted(roster.used_vehicles(roster.my_nick)))
        other_vehicles = [v for n in roster.display_names() if not roster.is_self_name(n)
                          for v in roster.used_vehicles(n)]
        profiles = {m: (player_br(vehicles, roster.hud_lang, m), player_br(other_vehicles, roster.hud_lang, m))
                    for m in MODES}
        mode = roster.br_mode
        if not any(other for _, other in profiles.values()):
            return False
        battle = Battle(s.stamp, vehicles, *profiles[mode], source, mode, evidence, profiles)
        with closing(sqlite3.connect(self.path, timeout=0.5)) as db, db:
            _schema(db)
            db.execute("BEGIN IMMEDIATE")
            key = s.row if s.owner == owner else None
            if not key:
                # 重连或再次导入时，优先匹配交战重合最多的一局。
                matches = Counter()
                for token in s.fingerprints:
                    match = db.execute("SELECT battle FROM signatures WHERE owner=? AND sig=?",
                                       (owner, token)).fetchone()
                    if match:
                        matches[match[0]] += 1
                if matches:
                    key = matches.most_common(1)[0][0]
            if key:
                row = db.execute(f"SELECT {_FIELDS},id FROM battles WHERE id=? AND owner=?", (key, owner)).fetchone()
                if row:
                    battle = _decode(row).merge(battle)
            cursor = db.execute(f"INSERT OR REPLACE INTO battles(id,owner,{_FIELDS}) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (key, owner, battle.stamp, json.dumps(battle.vehicles, ensure_ascii=False),
                                 *(battle.mine or (None, None)), *(battle.others or (None, None)), battle.source,
                                 _metadata(battle.mode, battle.evidence, battle.profiles)))
            new_key = cursor.lastrowid
            db.executemany("INSERT OR IGNORE INTO signatures VALUES(?,?,?)",
                           ((owner, token, new_key) for token in s.fingerprints))
        s.owner, s.row = owner, new_key
        return True
