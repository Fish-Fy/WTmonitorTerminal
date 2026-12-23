"""班长 / 壮丁自测：载具 BR 查表、按局判定、导出文字和 BR 表生成逻辑（不需要游戏，不联网）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.agent import squad_tier as st
from src.agent._br_index import BR, BR_RANGE
from src.agent.roster import Roster

sys.path.insert(0, str(ROOT / "tools"))
import build_br_index  # noqa: E402


def check_lookup() -> None:
    assert st.vehicle_br("T-80BVM") == (13.3, 13.3)
    assert st.vehicle_br("豹\u200b 2A7V") == (13.3, 13.3)          # 播报里的零宽字符
    assert st.vehicle_br("  ztz99a ") == (12.7, 12.7)
    low, high = st.vehicle_br("米格-29")
    assert low < high, (low, high)                                  # 短名对应多个型号
    assert st.vehicle_br("不存在的载具") is None
    assert st.player_br(["T-72B3", "T-80BVM", "未知车"]) == (13.3, 13.3)   # 取最高
    assert st.player_br(["不存在的载具"]) is None
    for key, value in BR.items():
        assert key == key.casefold() and "\u200b" not in key and 1.0 <= value <= 16.0, (key, value)
    for key, (low, high) in BR_RANGE.items():
        assert 1.0 <= low < high <= 16.0, (key, low, high)
    print(f"BR 表：单一 {len(BR)} 个，多型号 {len(BR_RANGE)} 个: OK")


def check_rules() -> None:
    tiers, top = st.classify_brs({
        "top": (13.3, 13.3), "one_step": (13.0, 13.0), "two_steps": (12.7, 12.7),
        "full_down": (12.3, 12.3), "range_split": (12.3, 13.0), "range_top": (13.0, 13.3), "none": None,
    })
    labels = {name: tier.label for name, tier in tiers.items()}
    print("本局最高", top, labels)
    assert top == 13.3
    assert labels == {"top": "班长", "one_step": "班长", "two_steps": "壮丁", "full_down": "壮丁",
                      "range_split": "未知", "range_top": "班长", "none": "未知"}, labels
    tiers, top = st.classify_brs({"a": (8.7, 8.7), "b": (8.3, 8.3), "c": (8.0, 8.0)})
    assert [tiers[n].label for n in "abc"] == ["班长", "班长", "壮丁"], tiers     # 差 0.4 仍算一档
    tiers, top = st.classify_brs({"a": None})
    assert top is None and tiers["a"].label == "未知"
    print("判定规则: OK")


def check_roster() -> None:
    roster = Roster("Me")
    lines = ["Alpha (豹 2A7V) 击毁了 Bravo (T-80BVM)",
             "Charlie (T-72B3) 击毁了 Alpha (豹 2A7V)",
             "Me (ZTZ99A) 击毁了 Charlie (T-72B3)",
             "Delta (2S38) 重创 Me (ZTZ99A)",
             "Echo (米格-29) 击毁了 Delta (2S38)"]
    for i, line in enumerate(lines, 1):
        roster.absorb_line(line, float(i * 30))
    tiers, top = roster.squad_tiers()
    labels = {name: tiers[name].label for name in roster.display_names()}
    print("本局最高", top, labels)
    assert top == 13.3
    assert labels["Alpha"] == "班长" and labels["Bravo"] == "班长"
    assert labels["Me"] == "壮丁" and labels["Charlie"] == "壮丁" and labels["Delta"] == "壮丁"
    assert labels["Echo"] in ("未知", "壮丁", "班长")
    counts, _top = roster.squad_counts()
    print("双方人数", counts)
    assert counts["friend"]["班长"] == 1 and counts["friend"]["壮丁"] == 1          # Alpha / Me
    assert counts["enemy"]["班长"] == 1 and counts["enemy"]["壮丁"] == 2            # Bravo / Charlie, Delta
    text = roster.to_text()
    assert "班长 / 壮丁（只按载具 BR，本局最高 BR 13.3）" in text, text
    assert "我方：班长 1 · 壮丁 1" in text and "敌方：班长 1 · 壮丁 2" in text, text
    assert "壮丁 · BR 12.7" in text, text                                          # Me 的 ZTZ99A
    empty = Roster("Me")
    assert empty.squad_tiers()[1] is None and "本局最高 BR ?" in empty.to_text()
    print("名单导出: OK")


def check_builder() -> None:
    csv_text = "\n".join([
        '"<ID|readonly|noverify>";"<English>";"<Chinese>";"<TChinese>";"<HChinese>"',
        '"tank_a_shop";"Tank A";"坦克\u200bA";"坦克A";"坦克A"',
        '"tank_a_1";"Tank";"坦克";"坦克";"坦克"',
        '"tank_a_2";"MBT";"主战坦克";"主戰坦克";"主战坦克"',
        '"tank_b_1";"Tank";"坦克";"坦克";"坦克"',
        '"tank_c_1";"▄Tank C";"▄坦克C";"▄坦克C";"▄坦克C"',
        '"tank_d_1";"Tank D";"坦克D";"坦克D";"坦克D"',
    ])
    wpcost = {"economicRankMax": 43,
              "tank_a": {"economicRankHistorical": 30}, "tank_b": {"economicRankHistorical": 33},
              "tank_c": {"economicRankHistorical": 12}, "tank_d": {"economicRankHistorical": 31}}
    single, ranged, stats = build_br_index.build(csv_text, wpcost)
    assert single["tank a"] == 11.0 and single["坦克a"] == 11.0, single
    assert ranged["tank"] == (11.0, 12.0) and ranged["坦克"] == (11.0, 12.0), ranged    # 同名、差 1.0
    assert "mbt" not in single and "主战坦克" not in single                            # 不收车型统称
    assert single["▄tank c"] == 5.0 and single["▄ tank c"] == 5.0                     # 标记后带空格的写法
    assert single["tank_d"] == 11.3 and single["tank d"] == 11.3                      # 内部 ID 也能查
    text = build_br_index.render(single, ranged)
    namespace: dict = {}
    exec(compile(text, "_br_index.py", "exec"), namespace)
    assert namespace["BR"]["tank a"] == 11.0 and namespace["BR_RANGE"]["tank"] == (11.0, 12.0)
    print("BR 表生成逻辑: OK", stats)


def main() -> int:
    check_lookup()
    check_rules()
    check_roster()
    check_builder()
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
