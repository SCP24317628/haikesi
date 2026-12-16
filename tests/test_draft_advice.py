"""Deterministic champion-select advice and read-only offscreen previews."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from haikesi.data import DataStore
from haikesi.draft_advice import bench_order, keystone_hint, lineup, primary_roles
from haikesi.game import GameState
from haikesi.quickplay import quickplay
from haikesi.runtime import resources


TEAM = ("1", "4", "99", "22", "11")
BENCH = ("45", "40", "201", "54")
ROLES = {"1": "mage", "4": "mage", "99": "mage", "22": "marksman", "11": "fighter",
         "45": "mage", "40": "support", "201": "tank", "54": "tank", "12": "tank"}
RANKS = {hid: {"rank": rank} for rank, hid in enumerate(
    ("45", "40", "1", "4", "99", "22", "11", "201", "54", "12"), 1)}


def test_primary_roles_ignore_secondary_and_missing_data():
    store = Mock()
    store._resource.return_value = {"raw": {"hero": [
        {"heroId": 99, "roles": ["mage", "support"]},
        {"heroId": 12, "roles": ["unknown", "tank"]},
        {"heroId": 40, "roles": []}, {"heroId": 1}, None,
    ]}}
    assert primary_roles(store) == {"99": "mage"}
    store._resource.return_value = {}
    assert primary_roles(store) == {}


def test_compare_every_pick_with_same_four_allies_then_use_rank_for_ties():
    bench = ("unknown", *BENCH)
    fits = lineup(TEAM, bench, "1", ROLES, {"201": ["1", "45"]})
    assert fits["1"] == fits["45"] and fits["1"].score < 0
    assert not fits["201"].partner and fits["54"].score == fits["201"].score
    assert "unknown" not in fits
    assert bench_order(bench, fits, RANKS) == ("201", "54", "40", "45", "unknown")
    fits = lineup(TEAM, bench, "1", ROLES, {"54": ["1", "11", "22"]})
    assert fits["54"].partner == "11"
    assert bench_order(bench, fits, RANKS)[:2] == ("54", "201")


def test_only_frontliner_has_value_even_if_the_position_is_already_covered_by_me():
    team = ("54", *TEAM[1:])
    fits = lineup(team, ("201", "40", "1"), "54", ROLES, {})
    assert fits["54"].score == fits["201"].score > fits["40"].score > fits["1"].score


@pytest.mark.parametrize("team, local", [
    (TEAM[:-1], "1"), (TEAM, None), (TEAM, "45"), ((*TEAM[:-1], "unknown"), "1"),
])
def test_no_reranking_without_four_known_allies(team, local):
    fits = lineup(team, BENCH, local, ROLES, {})
    assert not fits
    assert bench_order(BENCH, fits, RANKS) == BENCH


@pytest.fixture(scope="module")
def cards():
    root = resources() / "tencent"
    return DataStore(root, root, client=object()).augments()


@pytest.mark.parametrize("aid, runes", [
    ("1038", ("先攻", "黑暗收割")),
    ("1079", ("致命节奏", "征服者")),
    ("1149", ("余震", "冰川增幅")),
])
def test_keystone_pair_requires_matching_card_description(cards, aid, runes):
    detail = {"augments": [{"id": aid, "overall_rank": 2, "overall_tier": "A"}]}
    text = keystone_hint(detail, cards)
    assert cards[aid]["name"] in text and all(r in text for r in runes)
    changed = {aid: dict(cards[aid], desc=runes[0])}
    assert not keystone_hint(detail, changed)


def test_keystone_uses_overall_rank_and_does_not_promote_low_tiers(cards):
    rows = [{"id": "1038", "rank": 1, "overall_rank": 15, "overall_tier": "B"},
            {"id": "1079", "rank": 5, "overall_rank": 9, "overall_tier": "A"},
            {"id": "1149", "rank": 2, "overall_rank": True, "overall_tier": "S"}]
    text = keystone_hint({"augments": rows}, cards)
    assert cards["1079"]["name"] in text and cards["1038"]["name"] not in text
    low = keystone_hint({"augments": [dict(rows[0], overall_tier="C")]}, cards)
    assert cards["1038"]["name"] in low and "不必" in low
    assert not keystone_hint({"augments": [{"id": "1038", "rank": 1, "tier": "S"}]}, cards)
    assert not keystone_hint({"augments": rows}, {})
    unrelated = {"id": "3170", "overall_rank": 1, "overall_tier": "S"}
    assert not keystone_hint({"augments": [unrelated]}, {"3170": cards["1038"]})


def test_draft_advice_offscreen():
    subprocess.run([sys.executable, "-B", "-m", "tests.test_draft_advice"],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=35,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1"))


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt
    from haikesi.draft import DraftPanel, draft_tier

    block = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    root = resources() / "tencent"
    bundled = DataStore(root, root, client=object())
    heroes = bundled.heroes()
    versions = {}
    details = {"54": {"partners": [{"hero": "1", "rank": 1}, {"hero": "4", "rank": 2}],
                      "augments": [{"id": "1149", "overall_rank": 3, "overall_tier": "A"}]}}
    store = Mock()
    store.heroes.return_value = {hid: dict(heroes[hid], icon="") for hid in ROLES}
    store.hero_rank.return_value = RANKS
    store.augments.return_value = bundled.augments()
    store.items.return_value = {}
    store.hero_detail.side_effect = lambda hid: details.get(hid, {})
    store.metadata.side_effect = lambda key: {"sha256": versions.get(key, "initial")}
    store._resource.side_effect = {"heroes": {"raw": {"hero": [
        {"heroId": hid, "roles": [role]} for hid, role in ROLES.items()
    ]}}, "items": {}}.__getitem__
    panel = DraftPanel(store)
    state = GameState(connected=True, phase="ChampSelect", is_hex=True, game_id="first",
                      hero_id="1", team_ids=list(TEAM), bench_ids=list(BENCH))
    panel.refresh(state)
    assert panel.suggested == "54" and panel.preview_id == "1"
    best = panel.list.topLevelItem(1).child(0)
    assert best.text(1) == draft_tier(RANKS["54"]["rank"], len(RANKS))
    panel.list.setCurrentItem(best)
    assert panel.preview_id == "54" and panel.local == state.hero_id == "1"
    assert tuple(state.bench_ids) == BENCH and tuple(state.team_ids) == TEAM
    preview = panel.preview.toPlainText()
    assert all(tip in preview for tip in quickplay("54"))
    assert "余震" in preview and "冰川增幅" in preview
    assert heroes["4"]["name"] in preview and heroes["1"]["name"] not in preview

    # Only partner data changed. The manual preview must survive reordering.
    details["54"]["partners"] = []
    versions["hero_54"] = "new"
    panel.refresh(state)
    assert panel.suggested == "201" and panel.preview_id == "54"
    assert heroes["4"]["name"] not in panel.preview.toPlainText()

    state.team_ids[1] = "12"
    panel.refresh(state)
    assert panel.suggested == "40" and panel.preview_id == "54"
    state.hero_id = state.team_ids[0] = "40"
    state.bench_ids[1] = "1"
    panel.refresh(state)
    assert panel.suggested is None and panel.preview_id == "54"
    panel.search.setText(heroes["22"]["name"])
    assert panel.preview_id == "22" and state.hero_id == "40"
    state.game_id = "next"
    panel.refresh(state)
    assert panel.preview_id == "40" and not panel.search.text()
    state.team_ids.pop()
    panel.refresh(state)
    assert not panel.fits and panel.suggested is None
    assert panel.ordered == tuple(state.bench_ids)
    state.team_ids.append("999999")
    panel.refresh(state)
    assert not panel.fits and panel.suggested is None
    assert panel.ordered == tuple(state.bench_ids)
    state.team_ids = ["54", *TEAM[1:]]
    state.hero_id = "54"
    state.bench_ids = ["201", "999999"]
    panel.refresh(state)
    assert panel.preview_id == "54" and panel.suggested is None
    assert "999999" not in panel.fits
    panel.close()
    assert not block["attempts"]
