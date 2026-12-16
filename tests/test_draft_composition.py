"""Offline draft descriptions only need the packaged champion dictionary."""
from itertools import permutations

import pytest

from haikesi.data import DataStore
from haikesi.draft_composition import analyze
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def store():
    root = resources() / "tencent"
    return DataStore(root, root, client=object())


def test_chat_example_is_independent_of_seat_order(store):
    # Ornn, Braum, Caitlyn, Jinx, Draven
    for team in permutations(["516", "201", "51", "222", "119"]):
        assert analyze(list(team), store) == ("前排充足，物理输出偏多", "可考虑补充持续魔法伤害")


@pytest.mark.parametrize("ids, summary, suggestion", [
    ("54 111 115 99 45", "前排充足，魔法输出偏多", "持续物理伤害"),
    ("115 99 1 45 101", "缺少坦克前排，魔法输出偏多", "物理伤害的前排"),
    ("51 222 119 11 157", "缺少坦克前排，物理输出偏多", "魔法伤害的坦克"),
    ("122 86 51 115 99", "前排靠战士", "带控制的坦克"),
    ("201 51 115 99 40", "单人前排，物理魔法兼有", "保留现有搭配"),
    ("201 54 89 57 12", "前排较多", "远程持续输出"),
    ("16 37 40 117 350", "缺少坦克前排，辅助较多", "持续输出"),
    ("145 110 96 10 81", "缺少坦克前排", "带控制的坦克"),
])
def test_extreme_and_flexible_lineups(store, ids, summary, suggestion):
    text, tip = analyze(ids.split(), store)
    assert text == summary
    assert suggestion in tip


@pytest.mark.parametrize("ids", [
    [], ["51", "222", "119"], ["51", "222", "119", "11", "11"],
    ["0", "51", "222", "119", "11"], ["51", "222", "119", "11", "999999"],
    ["51", "222", "119", "11", "157", "201"],
])
def test_missing_or_unknown_slots_do_not_trigger_an_imbalance(store, ids):
    text, tip = analyze(ids, store)
    assert text in ("阵容尚未确定", "部分英雄定位未知")
    assert tip.startswith("等")


def test_all_bundled_heroes_get_short_chat_text(store):
    heroes = list(store.heroes())
    assert len(heroes) == 173
    for i in range(len(heroes)):
        team = (heroes + heroes[:4])[i:i + 5]
        summary, tip = analyze(team, store)
        assert "未知" not in summary and "未确定" not in summary
        for line in (summary, tip):
            assert 0 < len(line) <= 20
            assert not any(ch in line for ch in "\n\r：:")
