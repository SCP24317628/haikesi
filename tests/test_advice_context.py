"""Mechanism and counterfactual tests with the 16.24 offline roster."""
from itertools import permutations

import pytest

from haikesi.data import DataStore
from haikesi.runtime import resources
from haikesi.strategy import Strategy, REQUIRES, LINKS, TRADEOFFS, CONFLICTS, pair_reason


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("context"), client=object())


@pytest.fixture(scope="module")
def strategy(store):
    return Strategy(store)


def decide(store, strategy, hero, ids, picks=(), items=(), prefs=None):
    rows = store.recommend(hero, ids)
    source = [r.copy() for r in rows]
    strategy.advise(rows, hero, picks, items, prefs or {})
    winners = [r["id"] for r in rows if r["preferred"]]
    assert len(winners) <= 1
    for old, new in zip(source, rows):
        assert {k: old[k] for k in old if k != "preferred"} == {k: new[k] for k in old if k != "preferred"}
        assert not (new.get("reroll") and new["preferred"])
        assert "胜率" not in new.get("explanation", "")
    return winners, rows


def test_burn_needs_a_source_not_just_magic_penetration(store, strategy):
    ids = ["1030", "1045", "1048"]
    natural, _ = decide(store, strategy, "115", ids)
    boots, rows = decide(store, strategy, "115", ids, items=["3020"])
    assert natural == boots == ["1030"]
    assert all("法师之靴" not in r["explanation"] for r in rows)
    liandry, rows = decide(store, strategy, "115", ids, items=["6653"])
    assert liandry == ["1045"]
    assert all(x in rows[1]["explanation"] for x in ("兰德里的折磨", "灼烧", "冷却", "尤里卡"))


def test_heartsteel_task_changes_only_on_real_purchase(store, strategy):
    ids = ["1029", "1152", "1013"]
    for items in ([], ["1052"], ["3068"], ["3084"], ["223084"]):
        winner, rows = decide(store, strategy, "223", ids, picks=["1041"], items=items)
        ready = bool(set(items) & {"3084", "223084"})
        assert winner == (["1152"] if ready else ["1029"])
        assert ("已买" in rows[1]["explanation"]) == ready
        assert "层" in rows[1]["reason"] and "歌利亚巨人" not in rows[1]["explanation"]


def test_specific_item_and_two_part_quest_requirements(store, strategy):
    ids = ["1030", "1048", "1156"]
    for gear, tip in [([], "大帽和中娅"), (["3157"], "还需灭世者的死亡之帽"), (["3089"], "还需中娅沙漏"),
                      (["3157", "3089"], "大帽和中娅已齐")]:
        _, rows = decide(store, strategy, "99", ids, items=gear)
        assert tip in rows[2]["reason"]
    for aid, req in REQUIRES.items():
        assert strategy._explain(aid, set(), {}).caution
        for name in req.names:
            if any(v["name"] == name for v in store.items().values()):
                result = strategy._explain(aid, set(), {name: "mock"})
                assert result.bonus and name in result.detail
    for iid in ("3057", "3078", "3100", "6662", "2510", "3508"):
        result = strategy._explain("1996", set(), strategy._inventory([iid]))
        assert result.bonus and "咒刃" in result.detail


def test_full_and_single_spell_crit_are_directional(store, strategy):
    wins, rows = decide(store, strategy, "51", ["3123", "1336", "1077"], ["1048"], prefs={"3123": "boost"})
    assert wins == ["1336"] and rows[0]["reroll"] and "重叠" in rows[0]["reason"]
    assert "无尽" in rows[1]["reason"] and "已买" not in rows[1]["explanation"]
    wins, rows = decide(store, strategy, "51", ["1048", "1134", "1225"], ["3123"])
    assert wins == ["1048"] and "其他技能" in rows[0]["reason"] and not rows[0]["reroll"]


@pytest.mark.parametrize("aid,picks,word", [
    ("1022", {"2018"}, "急速"), ("1022", {"3018"}, "暴击伤害"), ("3060", {"1151"}, "同一技能"),
    ("1103", {"3060"}, "同一技能"), ("3018", {"3058"}, "转化"), ("1311", {"3059"}, "法力"),
    ("1030", {"1206", "1390"}, "法强转攻击力"), ("1097", {"1206", "1030"}, "魔法转物理"),
    ("1390", {"1129", "1206"}, "魔法转物理"), ("3036", {"1056", "3063"}, "溺水之赠礼"),
    ("1056", {"3036", "3063"}, "穿甲"),
])
def test_conversion_warnings_override_other_synergies(strategy, aid, picks, word):
    why = strategy._explain(aid, picks, strategy._inventory(["3003", "3089"]))
    assert not why.avoid and not why.bonus and why.caution
    assert word in why.detail and "不加快普攻" not in why.detail


def test_context_is_independent_of_slot_order_and_does_not_stack_bonus(store, strategy):
    ids = ["3094", "1181", "1319"]
    expected = None
    for picks in permutations(["1041", "1353"]):
        for gear in permutations(["3068", "3084", "3084"]):
            wins, rows = decide(store, strategy, "50", ids, picks, gear)
            assert wins == ["1181"] and all(v in rows[1]["explanation"] for v in ("歌利亚巨人", "坦克引擎"))
            if expected:
                assert expected == rows
            expected = rows
    assert strategy._explain("1181", {"1041", "1353"}, {}).bonus == strategy._explain("1181", {"1041"}, {}).bonus


def test_limit_reordering_and_reject_partial_or_duplicate_claims(strategy):
    def run(scope, grade="A", copy=False):
        ids = ["1105", "1045", "1045" if copy else "1136"]
        rows = [dict(id=a, rank=n, rank_scope=scope, tier=t, rarity="gold", preferred=n == 1)
                for a, n, t in zip(ids, (1, 9, 15), ("S", grade, "C"))]
        strategy.advise(rows, "115", ["2102"], [], {})
        return [r["id"] for r in rows if r["preferred"]]
    assert run("hero_overall") == ["1045"]
    assert run("hero_rarity") == ["1105"]
    assert run("hero_overall", "C") == ["1105"]
    assert not run("hero_overall", copy=True)


def test_next_card_advice_has_support_and_never_repeats_conflicts(store, strategy):
    ranks = {a["id"]: a["overall_rank"] for a in store.hero_detail("51")["augments"]}
    picks = {"1045", "1048", "1047"}
    next_cards = strategy.followups(picks, [], {"1036": "block"}, ranks)
    assert next_cards and len(next_cards) <= 3
    for rank, aid, reason in next_cards:
        assert rank and rank == ranks[aid] and aid not in picks | {"3123", "1036"}
        assert pair_reason(aid, picks, LINKS) in strategy._explain(aid, picks, {}).detail
        assert not pair_reason(aid, picks, TRADEOFFS + CONFLICTS)
    assert not strategy.followups(picks, [], {}, {})


def test_spell_advice_uses_the_current_champion(store, strategy):
    for hid, spell in [("51", "和平使者"), ("99", "光之束缚"), ("223", "巨舌鞭笞")]:
        _, rows = decide(store, strategy, hid, ["1103", "1004", "1088"])
        assert spell in rows[0]["explanation"]
        assert "封印" in rows[1]["explanation"]
