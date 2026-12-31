"""载具记忆器 (Roster)：从 /hudmsg 文案里记住"谁开什么载具、现在死没死"，并推出敌友。

为什么能从文本推敌友: 8111 不给阵营字段(damage 里 enemy 恒 false)、也不给"哪个是我"，
但真人之间的击杀文案有「甲 (载具) 击落了 乙 (载具)」结构。一条 甲→乙 的交战就意味**两端异营**，
于是全部记录构成一张图；只要用户给过一次自己的昵称，从我做 BFS 二分染色即可解出敌/友，
而且与消息到达顺序无关(所以这里存边、查询时解算，而不是增量地猜)。

识别结果仅保存在本局内存中。换图时由 MainWindow 重建名单，也可手动导出为文本。

存活判定只用**可证实的时间序证据**，没有证据就是"状态未知"，绝不默认存活：
    actor 出现在交战行             → 有作战活动
    victim 被"重创/致命攻击/引燃"   → 该时刻仍存活(只是受伤)
    victim 被"击落/击毁/击沉"       → 该时刻阵亡
    「X (机型) 已坠毁。」           → 该时刻阵亡
    「X 已掉线。」                   → 该时刻**离场**(注意: 真机上它几乎总紧跟一次阵亡,
                                      只代表"此刻不在战场", 不等于退出游戏, 之后还可翻回存活)
按局内时间取当前状态。同一秒优先采信掉线和阵亡；补发的嘉奖只补充载具记录。
单人句(掉线/坠毁/嘉奖)**只更新已存在的人**。

计数口径: `vehicles[model]` 是**提及次数**，不是击杀数 —— 同一条击杀链会连发
「致命攻击 / 重创 / 的攻击引燃了 / 击落了」多条文案，四句都会记一次机型。载具**集合**不受影响；
真要"我打下来几架"看 `stats(name)["killed_by_me"]`（只数击杀动词）。
AI、任务目标和弹药不进入名单，也不参与阵营推导和名单击杀数。混合事件仍记录真人一侧的状态和载具。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..i18n import tr
from .hudmsg import EN_KILL_VERBS, HudEvent, clean_text
from .squad_tier import CONSCRIPT, LEADER, UNKNOWN, MODES, SquadTier, classify_roster, format_br, mode_profile
from .vehicle_nations import vehicle_nation

# 动词分类: 击杀类 / 伤害类(不算击杀, 但同样是"两端异营"的边)
_KILL_VERBS: tuple[str, ...] = ("击落了", "击毁了", "击沉了", "击杀了", "消灭了")
_DAMAGE_VERBS: tuple[str, ...] = ("重创", "致命攻击", "引燃了", "击伤了", "攻击了")
# 单人句(只有主语)的状态短语: 短语 -> kind
_STATE_PHRASES: tuple[tuple[str, str], ...] = (
    ("已掉线", "left"), ("已坠毁", "crashed"),
    ("已退出战斗", "quit"), ("退出了战斗", "quit"), ("已离开战斗", "quit"), ("离开了战斗", "quit"),
    ("先拔头筹", "first_blood"),                       # 本局第一次击杀 => 开局标志
    ("最后一击", "last_kill"), ("最终赢家", "last_kill"), ("完成了一击", "last_kill"),
    ("获得嘉奖", "award"), ("杀！", "award"),
)
_END_AWARDS = frozenset(("最后一击", "最终赢家", "完成了一击", "最佳小队",
                         "final blow", "last blow", "best squad"))

# 「重创了」和「重创」含义一致；语气词要随动词消费，避免混进被击者昵称。
_VERB_FIND_RE = re.compile("|".join(
    f"(?P<verb>{re.escape(v)})(?:了)?" if v == "重创" else re.escape(v)
    for v in (*_KILL_VERBS, *_DAMAGE_VERBS)
))
_STATE_FIND_RE = re.compile("|".join(re.escape(p) for p, _k in _STATE_PHRASES))
_STATE_KIND = dict(_STATE_PHRASES)
_EN_DAMAGE = ("critically damaged", "severely damaged", "set afire", "set on fire", "damaged")
_EN_ACTIVE = re.compile(
    r"(?<= )(?P<verb>" + "|".join((*EN_KILL_VERBS, *_EN_DAMAGE)) + r")(?= )",
    re.IGNORECASE,
)
_EN_PASSIVE = re.compile(
    r"(?<= )(?:(?:has been|was) )?(?P<verb>" + "|".join((*EN_KILL_VERBS, *_EN_DAMAGE))
    + r") by(?= )", re.IGNORECASE,
)
_EN_SINGLE = re.compile(
    r"^(?P<subject>.+?) (?:(?P<left>has disconnected from the game)"
    r"|(?P<quit>has quit the battle|has left the battle)"
    r"|(?P<crashed>has crashed)|(?P<first_blood>has delivered the first strike)"
    r"|(?P<last_kill>has delivered the final blow)"
    r"""|(?P<award>has achieved ["“][^"”]+["”]))[.!]?$""",
    re.IGNORECASE,
)
_AWARD_TITLE = re.compile(r'''["“「](?P<title>[^"”」]+)["”」][.!。！]?$''')
_FIXED_KILL_AWARDS = {"双杀": 2, "三杀": 3, "double strike": 2, "triple strike": 3}
_NUMBERED_KILL_AWARD = re.compile(
    r"(?:(?:(?:空中|地面|水面|海上)载具\s*)?([0-9]{1,4})\s*连杀"
    r"|(?:连杀|多杀|连续无伤歼敌|(?:(?:ground|water) )?multi strike|shadow strike streak)"
    r"\s*[:：]?\s*[×x]\s*([0-9]{1,4}))",
    re.IGNORECASE,
)
# 操作数里的 "(载具)": 名字本身不含圆括号(战队前缀用 []^=╍╎ 等), 且真实文案存在
# "A (机型) 的**攻击引燃了** B (机型)" 这种动词带前缀填充的情况, 所以先按动词切两段,
# 再在每段里取最后一段 (...) 作载具、其之前的部分作名字。
_KILL_SET = frozenset(_KILL_VERBS)
_SPACE_RE = re.compile(r"\s+")
# 状态键 -> 中文标签(面板与导出共用)
# 击毁后显示「重生中」，明确离场才隐藏。
STATUS_LABELS: dict[str, str] = {"alive": "存活", "killed": "重生中", "left": "离场", "unknown": "状态未知"}
TEAM_LABELS = {"enemy": "敌方", "friend": "我方"}
STATUS_ORDER: tuple[str, ...] = ("alive", "killed", "left", "unknown")


def normalize_key(name: str) -> str:
    """归一化: 去不可见字符、去首尾空白、折叠内部空白、转小写。"""
    return _SPACE_RE.sub(" ", clean_text(name or "")).strip().lower()


# 嘉奖里的 ^TAG^ 可能写成「⋇ TAG^」。要求分隔空格的格式保留昵称内的标点。
_CLAN_PREFIX_RE = re.compile(
    r"^(?:(?:\^|⋇\s+)[^^\s]{1,24}\^|\[[^\[\]\s]{1,24}\]|=+[^=\s]{1,24}=+"
    r"|[╍╎][^╍╎\s]{1,24}[╍╎]|┾[^┾┿\s]{1,24}┿|┺[^┺┻\s]{1,24}┻"
    r"|╀[^╀\s]{1,24}╀|-[^-\s]{1,24}-|\.[^.\s]{1,24}\.|\*[^*\s]{1,24}\*)\s+")
NAME_LIMIT = 24         # 显示名字符上限，包含联队前缀。


def split_clan(name: str) -> tuple[str, str]:
    """拆成 (战队前缀含其后的空格, 昵称)。"""
    text = clean_text(name or "").strip()
    m = _CLAN_PREFIX_RE.match(text)
    if not m:
        return "", text
    return m.group(0), text[m.end():]


def player_key(name: str) -> str:
    """同一玩家在 HUD 的不同播报中共用一个档案。"""
    return normalize_key(split_clan(name)[1])


def short_name(name: str, limit: int = NAME_LIMIT, tail: str = "-") -> str:
    """面板显示用的短名: **整个名字(含战队前缀)统一截到 limit 个字符**, 超出以 tail 结尾。

    联队前缀计入显示名的 24 字符上限。
    计数按 Unicode 字符(CJK 一个字算一个); 全名始终留在 tooltip 里。
    """
    text = clean_text(name or "").strip()
    n = max(1, int(limit))
    if len(text) <= n:
        return text
    return f"{text[:n]}{tail}"


def is_self(name: str, my_nick: str) -> bool:
    """判断文案里的名字是不是"我": 忽略大小写/不可见符/战队前缀。"""
    key = player_key(my_nick)
    return bool(key) and player_key(name) == key


def _is_player_operand(name: str | None, vehicle: str | None) -> bool:
    # HUD 用「昵称 (载具)」显示玩家。AI、任务目标和弹药通常只有目标名，
    # 即使击毁时带 AI 前缀，受伤时也可能只出现机型，例如「米格-15bis ISh」。
    if not name or not vehicle:
        return False
    name_key, vehicle_key = normalize_key(name), normalize_key(vehicle)
    return (not name_key.startswith("weapons/") and not vehicle_key.startswith("weapons/")
            and name_key not in ("ai", "[ai]", f"ai{vehicle_key}", f"ai {vehicle_key}"))


@dataclass
class CombatEvent:
    kind: str                       # kill / damage / left / crashed / award / other
    actor: str | None = None
    actor_vehicle: str | None = None
    verb: str = ""
    victim: str | None = None
    victim_vehicle: str | None = None
    subject: str | None = None      # 单人句的主角(掉线/坠毁/嘉奖行)
    subject_vehicle: str | None = None
    time: float = 0.0
    raw: str = ""
    award_name: str = ""
    award_streak: int = 0

    @property
    def is_lethal(self) -> bool:
        return self.kind == "kill"

    @property
    def is_pair(self) -> bool:
        return bool(self.actor and self.victim)

    @property
    def actor_is_player(self) -> bool:
        return _is_player_operand(self.actor, self.actor_vehicle)

    @property
    def victim_is_player(self) -> bool:
        return _is_player_operand(self.victim, self.victim_vehicle)

    @property
    def is_player_pair(self) -> bool:
        return self.actor_is_player and self.victim_is_player

    @property
    def is_player_kill(self) -> bool:
        """真人击杀真人的致命交战: 击杀计数与连杀统计的统一口径。

        导弹/AI/任务目标等只要有一端不是真人就不算; 自击(归一化后同名)也不算。
        """
        if not (self.is_lethal and self.is_player_pair):
            return False
        actor_key, victim_key = player_key(self.actor or ""), player_key(self.victim or "")
        return bool(actor_key) and bool(victim_key) and actor_key != victim_key

    @property
    def player_death_name(self) -> str | None:
        if self.kind == "kill" and self.victim_is_player:
            return self.victim
        if self.kind == "crashed" and _is_player_operand(self.subject, self.subject_vehicle):
            return self.subject
        return None


def _squash(value: str | None) -> str:
    return _SPACE_RE.sub(" ", value or "").strip()


# 载具 = 操作数里最后一段 "(...)"; veh 用贪婪 .* 是为了能吃下 "台风 (AESA)" 这种自带括号的机型名
_VEH_TAIL_RE = re.compile(r"^(?P<name>.*?)\((?P<veh>.*)\)[^()]*$")


def _split_operand(chunk: str) -> tuple[str | None, str | None]:
    """把 "名字 (载具) [动词前缀填充]" 切成 (名字, 载具); 没括号就整段是名字。"""
    text = _squash(chunk)
    if not text:
        return None, None
    m = _VEH_TAIL_RE.match(text)
    if m:
        return (_squash(m.group("name")) or None), (_squash(m.group("veh")) or None)
    return text, None


def _parse_award(text: str) -> tuple[str, int]:
    match = _AWARD_TITLE.search(text)
    if not match:
        return "", 0
    title = match["title"].strip()
    name = _award_key(title)
    numbered = _NUMBERED_KILL_AWARD.fullmatch(name)
    if numbered:
        return title, int(numbered[1] or numbered[2])
    return title, _FIXED_KILL_AWARDS.get(name, 0)


def _award_key(title: str) -> str:
    return title.rstrip("!.！。").rstrip().casefold()


def _parse_english_line(text: str) -> CombatEvent | None:
    for pattern, reverse in ((_EN_PASSIVE, True), (_EN_ACTIVE, False)):
        for match in pattern.finditer(text):
            left, right = text[:match.start()], text[match.end():]
            # A verb inside a vehicle name is never the separator.
            if left.count("(") != left.count(")") or right.count("(") != right.count(")"):
                continue
            if reverse:
                left, right = right, left
            actor, actor_vehicle = _split_operand(left)
            victim, victim_vehicle = _split_operand(right.rstrip(".!"))
            if actor and victim:
                verb = match["verb"].lower()
                return CombatEvent("kill" if verb in EN_KILL_VERBS else "damage",
                                   actor=actor, actor_vehicle=actor_vehicle, verb=verb,
                                   victim=victim, victim_vehicle=victim_vehicle, raw=text)
    match = _EN_SINGLE.fullmatch(text)
    if match:
        subject, vehicle = _split_operand(match["subject"])
        award, streak = _parse_award(match["award"] or "")
        kind = "last_kill" if _award_key(award) in _END_AWARDS else match.lastgroup
        return CombatEvent(kind, subject=subject, subject_vehicle=vehicle,
                           verb=match[match.lastgroup], raw=text, award_name=award, award_streak=streak)
    return None


def parse_line(text: str) -> CombatEvent | None:
    """一行 HUD 文案 -> 事件。两方交战句优先; 否则识别单人句(掉线/坠毁/嘉奖); 都不像则 other。

    「发动机过热」「油温过高」「xxxtd! kd?NET_PLAYER_DISCONNECT_FROM_GAME」这类无人称噪声
    不匹配任何短语 -> kind=other, subject=None, 对名单零影响。
    """
    if not text:
        return None
    cleaned = _squash(clean_text(text))
    m = _VERB_FIND_RE.search(cleaned)
    if m:
        actor, actor_vehicle = _split_operand(cleaned[:m.start()])
        victim, victim_vehicle = _split_operand(cleaned[m.end():])
        if actor and victim:
            verb = m["verb"] or m[0]
            return CombatEvent(
                kind="kill" if verb in _KILL_SET else "damage",
                actor=actor, actor_vehicle=actor_vehicle, verb=verb,
                victim=victim, victim_vehicle=victim_vehicle, raw=cleaned)
    s = _STATE_FIND_RE.search(cleaned)
    if s:
        subject, subject_vehicle = _split_operand(cleaned[:s.start()])
        kind = _STATE_KIND[s.group(0)]
        award, streak = _parse_award(cleaned[s.end():]) if kind == "award" else ("", 0)
        if _award_key(award) in _END_AWARDS:
            kind = "last_kill"
        return CombatEvent(kind=kind, subject=subject,
                           subject_vehicle=subject_vehicle, verb=s.group(0), raw=cleaned,
                           award_name=award, award_streak=streak)
    return _parse_english_line(cleaned) or CombatEvent(kind="other", raw=cleaned)


@dataclass
class _Entry:
    display: str
    vehicles: dict[str, int] = field(default_factory=dict)
    killed_by_me: int = 0
    killed_me: int = 0
    seen: int = 0
    last_time: float = 0.0
    # (局内秒, 到达序号) 证据时刻; 空元组 = 无该类证据。用序号兜住 time 缺失/全 0 的情况。
    alive_at: tuple[float, int] = ()
    dead_at: tuple[float, int] = ()
    left_at: tuple[float, int] = ()
    # K-2: 击杀按"该玩家作为 击落/击毁/击沉 主语"统计, 并按其当时载具分桶
    kills: dict[str, int] = field(default_factory=dict)
    used_at: dict[str, tuple[float, int]] = field(default_factory=dict)   # 载具 -> 最近证据


class Roster:
    """本局的"人-载具-阵营-存活"档案。"""

    def __init__(self, my_nick: str = "", *, nation_assist: bool = False):
        self.my_nick = (my_nick or "").strip()
        self._entries: dict[str, _Entry] = {}
        self._edges: dict[tuple[str, str, str], int] = {}
        self._pins: dict[str, int] = {}                # 外部证据(击杀↔图标消失关联): key -> ±1
        self._teammates: set[str] = set()             # 8111 队伍/小队频道报告的发送者
        self._confirmed_camps: dict[str, int] = {}
        self._camps: dict[str, int] | None = None      # 1=与我同营, -1=敌(含可选系别辅助)
        self._raw_camps: dict[str, int] | None = None  # 只含原证据, 供票数/地图死亡等不可逆调用
        self._seq = 0                                   # 事件到达序, 用于时间序比较
        self._kill_seen: set[tuple[str, str, float]] = set()   # 同一次击杀的多条文案去重
        self._self_vehicle: str | None = None
        self.hud_lang = ""
        self.ground_battle = False
        self.arcade = False
        self.mode_override = ""
        # 可选系别辅助识别: 开关默认关; 同系 lethals 触发的整局锁独立于开关。
        self._nation_assist = bool(nation_assist)
        self._nation_locked = False
        self._nation_assisted: set[str] = set()
        # 配置了本人昵称时，开局即把本人加入名单。
        if self.my_nick:
            me = self._touch(player_key(self.my_nick), self.my_nick, 0.0)
            self._mark(me, "alive", 0.0, self._seq)

    # ---------------------------------------------------------- 采集
    def set_my_nick(self, nickname: str) -> None:
        """中途填写/纠正昵称时重新计算本人关系，保留本局名单与状态。"""
        old_key = player_key(self.my_nick)
        self.my_nick = nickname.strip()
        me_key = player_key(self.my_nick)
        if old_key != me_key:
            self._self_vehicle = None
            # 旧昵称那行若只是构造时自动加的「本人」、从没在文案里出现过，就删掉，
            # 否则它会以「未定阵营 · 存活」一直挂到本局结束。
            old = self._entries.get(old_key)
            if (old is not None and old.seen <= 1 and not old.vehicles and not old.kills
                    and not old.dead_at and not old.left_at and old_key not in self._teammates
                    and not any(old_key in edge[:2] for edge in self._edges)):
                del self._entries[old_key]
        self._invalidate_camps()
        self._pins.clear()
        for entry in self._entries.values():
            entry.display = self._preferred_display(entry.display)
            entry.killed_me = entry.killed_by_me = 0
        for actor, victim, _time in self._kill_seen:
            if actor == me_key:
                self._entries[victim].killed_by_me += 1
            if victim == me_key:
                self._entries[actor].killed_me += 1
        if me_key and me_key not in self._entries:
            me = self._touch(me_key, self.my_nick, 0.0)
            self._mark(me, "alive", 0.0, self._seq)

    def absorb_events(self, events: Iterable[HudEvent]) -> int:
        """返回"改动了名单"的事件数(供 UI 判断要不要刷新)。"""
        return sum(1 for e in events if self.absorb_line(e.msg, e.time))

    def absorb_line(self, msg: str, t: float = 0.0) -> bool:
        ev = parse_line(msg)
        if ev is None or ev.kind == "other":
            return False
        ev.time = t or ev.time
        return self.absorb(ev)

    def absorb(self, ev: CombatEvent) -> bool:
        s = self._seq + 1
        t = float(ev.time or 0.0)
        if ev.is_pair:
            if ev.verb:
                self.hud_lang = "en" if ev.verb.isascii() else "zh"
            changed = self._record_pair(ev, t, s)
        elif ev.subject:
            changed = self._record_single(ev, t, s)
        else:
            changed = False
        if changed:
            self._seq = s
        return changed

    def _record_pair(self, ev: CombatEvent, t: float, s: int) -> bool:
        assert ev.actor and ev.victim
        actor_is_player, victim_is_player = ev.actor_is_player, ev.victim_is_player
        ka, kv = player_key(ev.actor), player_key(ev.victim)
        player_kill = ev.is_player_kill
        kill_key = (ka, kv, t)
        if player_kill and t > 0 and kill_key in self._kill_seen:
            return False
        if actor_is_player:
            self._record_participant(ka, ev.actor, ev.actor_vehicle, "alive", t, s)
        if victim_is_player:
            self._record_participant(kv, ev.victim, ev.victim_vehicle,
                                     "dead" if ev.is_lethal else "alive", t, s)
        if not (actor_is_player and victim_is_player) or ka == kv:
            if actor_is_player or victim_is_player:
                self._invalidate_camps()                # 载具证据可能变了
            return actor_is_player or victim_is_player
        if player_kill:
            self._maybe_lock_nation(ev)
        key = (ka, kv, ev.kind)
        self._edges[key] = self._edges.get(key, 0) + 1
        if player_kill and kill_key not in self._kill_seen:
            # 真机同一次击杀会发两条文案(文案相同、id 不同) => 按 (击杀者,被击杀者,时间) 只算一次
            self._kill_seen.add(kill_key)
            veh = ev.actor_vehicle or "未知载具"
            ea, e_v = self._entries[ka], self._entries[kv]
            ea.kills[veh] = ea.kills.get(veh, 0) + 1
            me = player_key(self.my_nick)
            if ka == me:
                e_v.killed_by_me += 1
            if kv == me:
                ea.killed_me += 1
        self._invalidate_camps()                        # 图/载具证据变了, 染色缓存作废
        return True

    def _record_participant(self, key: str, name: str, vehicle: str | None,
                            state: str, t: float, s: int) -> None:
        entry = self._touch(key, name, t)
        assert vehicle
        self._record_vehicle(entry, vehicle, t, s)
        self._mark(entry, state, t, s)

    @staticmethod
    def _record_vehicle(entry: _Entry, vehicle: str, t: float, s: int) -> None:
        entry.vehicles[vehicle] = entry.vehicles.get(vehicle, 0) + 1
        entry.used_at[vehicle] = max(entry.used_at.get(vehicle, ()), (t, s))

    def _record_single(self, ev: CombatEvent, t: float, s: int) -> bool:
        assert ev.subject is not None
        e = self._entries.get(player_key(ev.subject))
        if e is None:
            return False                               # 单人句不扩名单
        e.last_time = max(e.last_time, t)
        if ev.subject_vehicle:
            self._record_vehicle(e, ev.subject_vehicle, t, s)
            self._invalidate_camps()                    # 单人句只补载具, 但会改变系别证据
        state = {"left": "left", "quit": "left", "crashed": "dead"}.get(ev.kind)
        if state:
            self._mark(e, state, t, s)
        return True

    @staticmethod
    def _mark(entry: _Entry, state: str, t: float, s: int) -> None:
        """越新的证据覆盖越旧的(用 (局内秒, 到达序) 比较, time 缺失时退化成到达序)。"""
        attr = {"alive": "alive_at", "dead": "dead_at", "left": "left_at"}[state]
        cur = getattr(entry, attr)
        if not cur or (t, s) >= cur:
            setattr(entry, attr, (t, s))

    def _preferred_display(self, display: str) -> str:
        """本人昵称用输入时的大小写，保留文案中的战队前缀。"""
        clan, name = split_clan(display)
        configured_clan, preferred = split_clan(self.my_nick)
        if preferred and normalize_key(name) == normalize_key(preferred):
            return (clan or configured_clan) + preferred
        return display.strip()

    def _touch(self, key: str, display: str, t: float) -> _Entry:
        e = self._entries.get(key)
        if e is None:
            e = self._entries[key] = _Entry(display=self._preferred_display(display))
            self._invalidate_camps()
        elif split_clan(display)[0] and not split_clan(e.display)[0]:
            e.display = self._preferred_display(display)
        e.seen += 1
        e.last_time = max(e.last_time, t or 0.0)
        return e

    # ---------------------------------------------------------- 系别辅助
    @property
    def nation_assist(self) -> bool:
        """面板开关的当前值(偏好由 MainWindow 持久化)。"""
        return self._nation_assist

    @property
    def nation_locked(self) -> bool:
        """本局是否已因"不同真人 lethal 双方同系"整局停用系别辅助。"""
        return self._nation_locked

    def set_nation_assist(self, enabled: bool) -> bool:
        """切换系别辅助。已锁定的本局不会因此解封；新局由新的 Roster 重置。"""
        enabled = bool(enabled)
        if enabled == self._nation_assist:
            return False
        self._nation_assist = enabled
        self._invalidate_camps()
        return True

    def set_nation_locked(self, locked: bool = True) -> None:
        """把整局锁迁移到重建后的 Roster(同局"清空名单"不得绕过)。

        只允许加锁; 新局要靠新建 Roster 解锁, 不给"再调一次 False"留后门。
        """
        if not locked or self._nation_locked:
            return
        self._nation_locked = True
        self._invalidate_camps()

    def _invalidate_camps(self) -> None:
        self._camps = None
        self._raw_camps = None
        self._nation_assisted.clear()

    def _maybe_lock_nation(self, ev: CombatEvent) -> None:
        """不同真人 lethal 双方本次载具同系 -> 本局整局停用系别辅助。"""
        if self._nation_locked:
            return
        nation = vehicle_nation(ev.actor_vehicle)
        if nation and vehicle_nation(ev.victim_vehicle) == nation:
            self.set_nation_locked()

    def _apply_nation_assist(self, camps: dict[str, int],
                             adjacent: dict[str, dict[str, bool]]) -> None:
        """只为与原证据隔离、且所有系别推断一致的交战组补色。"""
        sides: dict[str, set[int]] = {}
        candidates: dict[str, str] = {}
        for key, entry in self._entries.items():
            nations = {vehicle_nation(vehicle) for vehicle in entry.used_at} - {None}
            if len(nations) != 1:
                continue
            nation = nations.pop()
            if key in self._confirmed_camps:
                sides.setdefault(nation, set()).add(camps[key])
            elif key not in camps:
                candidates[key] = nation
        proposals = {key: next(iter(sides[nation])) for key, nation in candidates.items()
                     if len(sides.get(nation, ())) == 1}
        seen = set()
        for root, side in proposals.items():
            if root in seen:
                continue
            inferred = {root: side}
            queue = [root]
            consistent = True
            for current in queue:
                expected = -inferred[current]
                for other in adjacent[current]:
                    if other in camps or other in self._pins:
                        consistent = False
                    elif other in inferred:
                        consistent &= inferred[other] == expected
                    else:
                        # 多系/无系别证据的玩家不猜, 也不拿他当传播桥梁。
                        if other not in candidates or len(sides.get(candidates[other], ())) > 1:
                            continue
                        inferred[other] = expected
                        queue.append(other)
            seen.update(inferred)
            if consistent and root not in self._pins and all(
                    proposals.get(key, camp) == camp for key, camp in inferred.items()):
                camps.update(inferred)
                self._nation_assisted.update(inferred)

    def assisted_by_nation(self, name: str) -> bool:
        self._resolve()
        return player_key(name) in self._nation_assisted

    # ---------------------------------------------------------- 阵营解算
    def confirm_teammate(self, name: str) -> bool:
        """记住队伍频道身份。等此人出现在战斗文案后才显示名单行。"""
        key = player_key(name)
        if not key or key in self._teammates:
            return False
        self._teammates.add(key)
        self._invalidate_camps()
        return key in self._entries

    def pin_camp(self, name: str, camp: int) -> bool:
        """外部证据(击杀文案 ↔ 地图图标消失关联)钉一个阵营: camp +1=我方 / -1=敌方。

        优先级低于本人和队伍频道及其交战关系。
        同人正反冲突保留先到; 我本人永不被钉; 只钉名单里已有的人。返回是否采纳。
        """
        if not name or self.is_self_name(name):
            return False
        key = player_key(name)
        if key not in self._entries or key in self._pins:
            return False
        self._pins[key] = 1 if camp > 0 else -1
        self._invalidate_camps()                        # 染色缓存作废
        return True

    def _resolve(self) -> dict[str, int]:
        if self._camps is not None:
            if self._raw_camps is None:              # 外部直接塞缓存时也保住原始图
                self._raw_camps = dict(self._camps)
            return self._camps
        me = player_key(self.my_nick)
        adjacent: dict[str, dict[str, bool]] = {key: {} for key in self._entries}
        for a, b, kind in self._edges:
            lethal = kind == "kill" or adjacent[a].get(b, False)
            adjacent[a][b] = adjacent[b][a] = lethal
        camps = {key: 1 for key in self._entries if key == me or key in self._teammates}
        frontier = camps.copy()
        ambiguous: set[str] = set()
        while frontier:
            damage: dict[str, set[int]] = {}
            kills: dict[str, set[int]] = {}
            for key, camp in frontier.items():
                for other, lethal in adjacent[key].items():
                    if other not in camps and other not in ambiguous:
                        (kills if lethal else damage).setdefault(other, set()).add(-camp)
            damage.update(kills)                       # 同一步距离下优先采信直接击杀
            ambiguous.update(key for key, sides in damage.items() if len(sides) > 1)
            frontier = {key: sides.pop() for key, sides in damage.items() if len(sides) == 1}
            camps.update(frontier)
        self._confirmed_camps = camps.copy()

        # 地图补证只用于还未确认的连通分量。同一分量的补证必须给出一致的阵营。
        examined = set(camps) | ambiguous
        for key, camp in self._pins.items():
            if key in examined:
                continue
            relative = {key: camp}
            queue = [key]
            consistent = True
            for current in queue:
                for other in adjacent[current]:
                    if other in examined:
                        continue
                    expected = -relative[current]
                    if other in relative:
                        consistent &= relative[other] == expected
                    else:
                        relative[other] = expected
                        queue.append(other)
            examined.update(relative)
            if consistent and all(self._pins.get(name, side) == side for name, side in relative.items()):
                camps.update(relative)
        # 不可逆的票数/地图死亡调用只认这一份原始图; 系别辅助只进下面的展示缓存。
        self._raw_camps = camps.copy()
        if self._nation_assist and not self._nation_locked:
            self._apply_nation_assist(camps, adjacent)
        self._camps = camps
        return camps

    def _resolve_raw(self) -> dict[str, int]:
        """原证据解算(本人/队聊/击杀图/地图 pin), 不含系别辅助。"""
        if self._camps is None:
            self._resolve()
        return self._raw_camps if self._raw_camps is not None else {}

    def side_of_original(self, name: str) -> str:
        """只按原证据判断阵营, 供票数/地图死亡等不可撤销的副作用使用。"""
        return self._side_for(player_key(name), self._resolve_raw())

    # ---------------------------------------------------------- 归属分类
    def is_self_name(self, name: str | None) -> bool:
        """没配昵称时永远 False —— 不凭空造归属。"""
        return bool(self.my_nick) and is_self(name or "", self.my_nick)

    def classify(self, ev_or_text) -> str:
        """这条交战对"我"而言是什么: self_action / self_victim / ally_action / enemy_action / unknown。

        只看发起方阵营: 图上推不出关系的人一律 unknown(宁可不知道, 也不猜成敌方)。
        """
        ev = parse_line(ev_or_text) if isinstance(ev_or_text, str) else ev_or_text
        if ev is None or not ev.is_pair:
            return "unknown"
        if self.is_self_name(ev.actor):
            return "self_action"
        if self.is_self_name(ev.victim):
            return "self_victim"
        side = self.side_of(ev.actor or "")
        if side == "friend":
            return "ally_action"
        if side == "enemy":
            return "enemy_action"
        return "unknown"

    def _side_for(self, key: str, camps: dict[str, int]) -> str:
        if key == player_key(self.my_nick) and key:
            return "me"
        camp = camps.get(key)
        if camp == 1:
            return "friend"
        if camp == -1:
            return "enemy"
        return "unknown"

    def side_of(self, name: str, *, confirmed_only: bool = False) -> str:
        camps = self._resolve()
        return self._side_for(player_key(name), self._confirmed_camps if confirmed_only else camps)

    # ---------------------------------------------------------- 存活状态
    def status_of(self, name: str) -> str:
        """alive / killed / left / unknown —— 取三类证据里时间序最新的那条, 没证据就 unknown。"""
        e = self._entries.get(player_key(name))
        if e is None:
            return "unknown"
        return self._status_for(e)

    @staticmethod
    def _status_for(e: _Entry) -> str:
        best = (), "unknown"
        for priority, (state, val) in enumerate(
            (("alive", e.alive_at), ("killed", e.dead_at), ("left", e.left_at))
        ):
            if not val:
                continue
            t, seq = val
            order = (t, priority, seq) if t > 0 else (t, seq, priority)
            if order > best[0]:
                best = order, state
        return best[1]

    def by_status(self, side: str) -> dict[str, dict[str, dict[str, int]]]:
        """某阵营下按存活状态分组(只返回非空组), 供面板细分未定阵营。"""
        camps = self._resolve()
        out: dict[str, dict[str, dict[str, int]]] = {}
        for key, e in self._entries.items():
            if self._side_for(key, camps) != side:
                continue
            out.setdefault(self._status_for(e), {})[e.display] = dict(e.vehicles)
        return {s: out[s] for s in STATUS_ORDER if s in out}

    def names(self) -> list[str]:
        return [e.display for e in self._entries.values()]

    def self_display_name(self) -> str:
        """显示本人时优先采用文案里带战队前缀的名字。"""
        entry = self._entries.get(player_key(self.my_nick))
        return entry.display if entry else self.my_nick

    def display_names(self) -> list[str]:
        return self.names()

    def vehicles(self, name: str) -> dict[str, int]:
        e = self._entries.get(player_key(name))
        return dict(e.vehicles) if e else {}

    def set_self_vehicle(self, vehicle: str | None) -> bool:
        """用 `/indicators` 的 `type` 兜住"我这局开的是什么"。返回是否发生变化。

        文案里通常根本没有我自己的载具(除非我参与击杀/被击落), 所以本人载具得靠遥测补。
        """
        v = (vehicle or "").strip()
        if not v or not self.my_nick:
            return False
        e = self._entries.get(player_key(self.my_nick))
        if e is None:
            return False
        if self._self_vehicle == v and e.used_at.get(v):
            return False
        self._self_vehicle = v
        self._seq += 1
        e.used_at[v] = (float(e.last_time), self._seq)   # 最新序 => current_vehicle 取它
        self._invalidate_camps()                         # 本人系别锚点变了
        return True

    # ---------------------------------------------------------- 击杀统计(K-2)
    def kills_by_vehicle(self, name: str) -> dict[str, int]:
        """该玩家作为「击落/击毁/击沉」主语的击杀数, 按其当时使用的载具分桶。"""
        e = self._entries.get(player_key(name))
        return dict(e.kills) if e else {}

    def kill_count(self, name: str) -> int:
        e = self._entries.get(player_key(name))
        return sum(e.kills.values()) if e else 0

    def used_vehicles(self, name: str) -> list[str]:
        """本局用过的载具, 按最近使用排在前面。"""
        e = self._entries.get(player_key(name))
        if not e:
            return []
        return [v for v, _ in sorted(e.used_at.items(), key=lambda kv: kv[1], reverse=True)]

    def current_vehicle(self, name: str) -> str | None:
        used = self.used_vehicles(name)
        return used[0] if used else None

    def stats(self, name: str) -> dict[str, Any]:
        e = self._entries.get(player_key(name))
        if not e:
            return {"vehicles": {}, "killed_by_me": 0, "killed_me": 0, "seen": 0,
                    "last_time": 0.0, "status": "unknown", "status_time": 0.0,
                    "kills": {}, "kill_count": 0, "current_vehicle": None}
        st = self._status_for(e)
        t = {"alive": e.alive_at, "killed": e.dead_at, "left": e.left_at}[st][0] if st != "unknown" else 0.0
        return {"vehicles": dict(e.vehicles), "killed_by_me": e.killed_by_me,
                "killed_me": e.killed_me, "seen": e.seen, "last_time": e.last_time,
                "status": st, "status_time": t, "kills": dict(e.kills),
                "kill_count": sum(e.kills.values()), "current_vehicle": self.current_vehicle(name)}

    def roster(self, side: str) -> dict[str, dict[str, int]]:
        camps = self._resolve()
        out: dict[str, dict[str, int]] = {}
        for key, e in self._entries.items():
            if self._side_for(key, camps) == side:
                out[e.display] = dict(e.vehicles)
        return out

    # ---------------------------------------------------------- 导出(仅本局, 不落盘)
    def _fmt_t(self, t: float) -> str:
        return f"{int(t // 60):02d}:{int(t % 60):02d}" if t else "-"

    @property
    def br_mode(self) -> str:
        if self.mode_override:
            return self.mode_override
        # 陆战中途换飞机不能把整局切到空战。没有地图信号时用已出现的地面载具补判。
        ground = self.ground_battle or any(
            mode_profile(v, self.hud_lang)[3] is not None and mode_profile(v, self.hud_lang)[0] is None
            for entry in self._entries.values() for v in entry.used_at)
        return ("ground" if ground else "air") + ("_ab" if self.arcade else "_rb")

    def squad_tiers(self) -> tuple[dict[str, SquadTier], float | None]:
        """本局每个玩家的班长 / 壮丁（只按载具 BR，见 squad_tier.py），以及本局最高 BR。"""
        return classify_roster(self)

    def squad_counts(self) -> tuple[dict[str, dict[str, int]], float | None]:
        """{"friend"/"enemy"/"unknown": {班长/壮丁/未知: 人数}}；本人算在 friend。只算不存。"""
        tiers, top = self.squad_tiers()
        counts = {side: {label: 0 for label in (LEADER, CONSCRIPT, UNKNOWN)}
                  for side in ("friend", "enemy", "unknown")}
        for name, tier in tiers.items():
            side = self.side_of(name)
            counts["friend" if side == "me" else side][tier.label] += 1
        return counts, top

    def _line_for(self, display: str, *, own: bool = False, tier: SquadTier | None = None) -> str:
        """一行 = 昵称 + 击杀数 + 当前载具 + 状态；各载具明细走 `kills_detail()`(悬停)。"""
        st = self.stats(display)
        # 重生中的人当前载具未知: 死时开的那架已是历史, 不再冒充"当前载具"(导出里括注留档)
        veh = st["current_vehicle"] or "?"
        if st["status"] == "killed":
            veh = tr('?（原 {0}）', st['current_vehicle']) if st["current_vehicle"] else "?"
        parts = [tr('击杀 {0}', st['kill_count']), veh, tr(STATUS_LABELS[st["status"]])]
        if st["status"] != "unknown":
            parts[-1] += f"@{self._fmt_t(st['status_time'])}"
        if st["killed_by_me"]:
            parts.append(tr('被我击落{0}', st['killed_by_me']))
        if st["killed_me"]:
            parts.append(tr('击落我{0}', st['killed_me']))
        if tier is not None:
            parts.append(tr('{0} · BR {1}', tr(tier.label), format_br(tier.br)))
        name = tr('{0}（本人）', display) if own else display
        return f"  {name}  [{' · '.join(parts)}]"

    def kills_detail(self, name: str) -> list[tuple[str, int]]:
        """本局用过的每个载具及其击杀数（只开过没杀过的显示 0）。"""
        used = self.used_vehicles(name)
        kills = self.kills_by_vehicle(name)
        rows = [(v, kills.get(v, 0)) for v in used]
        rows += [(v, n) for v, n in kills.items() if v not in used]
        return sorted(rows, key=lambda kv: (-kv[1], kv[0]))

    def to_text(self) -> str:
        parts: list[str] = []
        tiers, top = self.squad_tiers()
        top_high = max((tier.br[1] for tier in tiers.values() if tier.br is not None), default=top)
        displayed = set(self.display_names())
        own = displayed.intersection(self.roster("me"))
        for side, title in TEAM_LABELS.items():
            grouped = displayed.intersection(self.roster(side))
            if side == "friend":
                grouped.update(own)
            if grouped:
                parts.append(f"== {tr(title)} ({len(grouped)}) ==")
                parts += [self._line_for(name, own=name in own, tier=tiers.get(name))
                          for name in sorted(grouped, key=str.lower)]
        unknown_groups = self.by_status("unknown")
        if unknown_groups:
            total = sum(len(v) for v in unknown_groups.values())
            parts.append(f"== {tr('未定阵营 ({0})', total)} ==")
            for status in STATUS_ORDER:
                rows = unknown_groups.get(status)
                if not rows:
                    continue
                parts.append(f"  -- {tr(STATUS_LABELS[status])} ({len(rows)}) --")
                parts += [self._line_for(d, tier=tiers.get(d)) for d in sorted(rows, key=str.lower)]
        if tiers:
            counts, _top = self.squad_counts()
            if top is None:
                top_text = "?"
            elif top_high is not None and top_high > top:
                top_text = f"{top:.1f}–{top_high:.1f}"     # 遇歧义显示已识别最高 BR 的下界–上界
            else:
                top_text = f"{top:.1f}"
            parts.append("")
            parts.append(tr('班长 / 壮丁（按{0}估算，本局已识别最高 BR {1}）', tr(MODES[self.br_mode]), top_text))
            for side, title in (("friend", "我方"), ("enemy", "敌方"), ("unknown", "未定阵营")):
                count = counts[side]
                if any(count.values()):
                    parts.append("  " + tr('{0}：班长 {1} · 壮丁 {2} · 未知 {3}', tr(title),
                                            count[LEADER], count[CONSCRIPT], count[UNKNOWN]))
        return "\n".join(parts)
