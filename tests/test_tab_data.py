"""Static snapshots and in-memory controls only. No client or online lookup."""
from itertools import product
from types import SimpleNamespace

import pytest

from haikesi import tab_data as tab
from haikesi.data import DataStore
from haikesi.recommendation import top_augments
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("tab"), client=object())


@pytest.mark.parametrize("qualities, expected", [
    (["silver"], (2.1, 57.2, 40.7)),
    (["gold"], (33.3, 40.3, 26.4)),
    (["gold", "gold"], (26.1, 41.9, 32.0)),
    (["gold", "gold", "prismatic"], (33.3, 48.7, 18.0)),
    (["prismatic"], (32.6, 48.9, 18.5)),
    (["prismatic", "gold"], (33.5, 48.2, 18.3)),
    (["gold", "prismatic"], (34.6, 48.6, 16.8)),
    (["silver", "silver", "prismatic"], (40.9, 43.2, 15.9)),
    (["prismatic", "prismatic", "prismatic"], (36.4, 46.7, 16.9)),
])
def test_predictor_prefixes(qualities, expected):
    assert tab.next_odds(qualities) == tab.next_odds(tuple(qualities)) == expected


@pytest.mark.parametrize("invalid", [
    None, [], ["gold"] * 4, ["gold"] * 5, ["gold", None], ["silver", "?", "prismatic"],
    ["G"], "gold", ["黄金"], ["platinum"], [["gold"]], {"gold", "silver"}, [1],
])
def test_incomplete_unknown_or_finished_history(invalid):
    assert tab.next_odds(invalid) is None


def test_all_39_ordered_paths_and_display_rounding():
    results = [tab.next_odds(path)
               for n in (1, 2, 3) for path in product(("silver", "gold", "prismatic"), repeat=n)]
    assert len(results) == 39
    for row in results:
        assert len(row) == 3
        assert all(type(x) is float and round(x, 1) == x and 0 <= x <= 100 for x in row)
        assert sum(row) == pytest.approx(100, abs=.10001)


def test_normal_quality_requires_a_complete_consistent_offer(store):
    assert tab.quality_of(store, 1029) == "gold"
    assert tab.quality_of(store, "1058") == "prismatic"
    assert tab.quality_of(store, "2016") == "silver"
    assert tab.offer_quality(store, ("1029", "3081", "3086")) == "gold"
    assert tab.offer_quality(store, [1029, 3081, 3086, 1390]) == "gold"
    for bad in (None, [], [1029, 3081], [1029, 3081, None], [1029, 3081, 88888],
                [1029, 3081, 1058], [1029, 3081, "1029"], [1029, 3081, 3176],
                [3170, 3171, 3172], [3170, 3171, 3172, 3173]):
        assert tab.offer_quality(store, bad) is None
    for aid in (None, 3170, 3171, 3172, 3173, 3176, "?", 99999):
        assert tab.quality_of(store, aid) is None


def test_special_modes_and_missing_rarity_are_not_normal_gold():
    catalog = {"1": {"rarity": "gold", "modes": ["CHERRY"]},
               "2": {"rarity": None}, "3": {"rarity": "legendary"}}
    fake = SimpleNamespace(augments=lambda: catalog)
    for aid in catalog:
        assert tab.quality_of(fake, aid) is None


@pytest.mark.parametrize("picks", [[], ["3081"], ["3081", "1029"], [1030, 1029, 3081, 1029]])
def test_kaisa_reference_and_first_legendary_are_separate(store, picks):
    rows = tab.synergies(store, "145", picks)
    assert [(a, b) for a, b, *_ in rows] == [("1029", "3086"), ("1029", "1058"), ("1029", "2016")]
    assert [label for *_, label in rows] == ["卡莎双选胜率 61.9%", "效果推断", "效果推断"]
    assert "攻击特效" in rows[0][2] and "冷却" in rows[1][2] and "蓝" in rows[2][2]


def test_owned_card_and_owned_partner_take_priority(store):
    rows = tab.synergies(store, 145, ["1030", "1097"])
    assert rows[0][:2] == ("1030", "1097")
    assert all(a == "1030" for a, *_ in rows)
    rows = tab.synergies(store, 145, ["1058", "1029"])
    assert rows[0][:2] == ("1029", "1058")
    rows = tab.synergies(store, 145, ["3086"])
    assert rows[0][:2] == ("3086", "1029") and "61.9%" in rows[0][3]


def test_source_scope_and_hero_filtered_combinations(store):
    ziggs = tab.synergies(store, "115", [1029])
    assert ("1029", "3086") in [row[:2] for row in ziggs]
    assert all(row[3] == "效果推断" for row in ziggs)
    assert tab.synergies(store, "115", ["1030"])[0][:2] == ("1030", "3060")
    burn = tab.synergies(store, "115", ["1045"])
    assert burn[0][:2] == ("1045", "1028")
    assert "1092" not in {b for _, b, *_ in burn}  # Absent from Ziggs's 101 pool.
    assert "2016" not in {b for _, b, *_ in tab.synergies(store, "234", ["1029"])}
    for hid in (None, "", 0, "?", "999999"):
        assert tab.synergies(store, hid, [1029]) == []


def test_never_promote_conflicting_effects_or_fabricate_a_pair(store):
    rows = tab.synergies(store, 145, ["1004", "3055"])
    assert all(a != "3055" and b not in ("1088", "3118", "3055") for a, b, *_ in rows)
    fake = SimpleNamespace(augments=store.augments, metadata=lambda _: {},
                           hero_detail=lambda _: {"augments": [{"id": "3081"}]})
    assert tab.synergies(fake, 145, ["3081"]) == []


def test_all_bundled_heroes_use_only_their_own_top_cards_and_eligible_partners(store):
    catalog = store.augments()
    for hid in store.heroes():
        detail = store.hero_detail(hid)
        cards = {r["id"] for r in detail["augments"]}
        anchors = set(top_augments(store, hid, detail))
        rows = tab.synergies(store, hid, [])
        assert len(rows) <= 3 and len({b for _, b, *_ in rows}) == len(rows)
        if any(set(tab._LINKS.get(a, {})) & cards for a in anchors):
            assert rows, hid
        for a, b, why, evidence in rows:
            assert a in anchors and b in cards and a != b
            assert a in catalog and b in catalog and why
            assert "%" not in evidence or (hid == "145" and {a, b} == {"1029", "3086"})


def test_inferred_links_are_symmetric_and_identified(store):
    catalog = store.augments()
    for a, links in tab._LINKS.items():
        for b, why in links.items():
            assert a != b and a in catalog and b in catalog
            assert why == tab._LINKS[b][a] and 1 <= len(why) <= 40
            assert "%" not in why
