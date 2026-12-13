"""Hero-specific ratings and the two independent Tencent 101 leaderboards."""
from __future__ import annotations

import pytest

from haikesi.app import pick_text
from haikesi.data import DataStore
from haikesi.presentation import hero_html
from haikesi.recommendation import best_heroes, hero_matches, top_augments
from haikesi.runtime import resources


@pytest.fixture
def store(tmp_path):
    return DataStore(resources() / "tencent", tmp_path)


def test_hero_top_three_mirror_the_official_total_ranks(store):
    heroes = store.hero_rank()
    dictionary = store.augments()
    for hid, row in heroes.items():
        records = store.hero_detail(hid)["augments"]
        top = sorted((r["overall_rank"], r["id"]) for r in records if r["overall_rank"] in (1, 2, 3))
        assert [aid for rank, aid in top] == row["top_augments"], hid
        assert len(top) == 3 and all(aid in dictionary for rank, aid in top)


def test_december_12_leaderboards_match_tencent_and_sixth_portrait_is_excluded(store):
    if store.metadata("augment_rank")["stat_date"] != "2026-12-12":
        pytest.skip("Screenshot comparison is specific to the 12 December snapshot")
    assert store.hero_rank()["4"]["top_augments"] == ["2062", "3075", "1004"]
    page = hero_html(store, "4")
    assert page.index("英雄优选") < page.index("回响施放") < page.index("反冲") < page.index("回归基本功")
    board = store.augment_rank()
    assert best_heroes(board["3081"]) == ["136", "30", "119", "67", "22"]
    assert best_heroes(board["1353"]) == ["223", "36", "875", "50", "31"]
    assert "1353" not in hero_matches(store, "412", store.hero_detail("412"), board)[1]
    assert store.recommend("136", ["3081"])[0]["match"] == "最适配"


def test_one_round_winner_and_independent_list_labels(store):
    if store.metadata("augment_rank")["stat_date"] != "2026-12-12":
        pytest.skip("Replay uses the 12 December Swain snapshot")
    rows = store.recommend("50", ["1015", "1353", "1041", "2087"])
    assert [r["match"] for r in rows] == ["双榜优选", "双榜优选", "最适配", ""]
    assert [r["preferred"] for r in rows] == [False, True, False, False]
    assert all("%" not in "".join(pick_text(r)) for r in rows)
    # A ranked choice can win the round even when the other two cards have portraits.
    rows = store.recommend("50", ["3263", "2132", "1413"])
    assert [r["match"] for r in rows] == ["最适配", "", "最适配"]
    assert [r["preferred"] for r in rows] == [False, True, False]
    pending = store.recommend("50", ["1353", None, "2087"])
    assert not any(r["preferred"] for r in pending)
    assert not pending[1]["match"]
    assert not any(r["match"] for r in store.recommend(None, ["1353", "1041", "3081"]))


def test_do_not_mix_different_days_or_use_rarity_to_replace_missing_ranks(store, monkeypatch):
    detail = {"augments": [{"id": str(i), "overall_rank": i, "rank": 5 - i} for i in range(1, 5)]}
    monkeypatch.setattr(store, "metadata", lambda key: {"stat_date": "2026-12-12" if key == "hero_50" else "2026-12-11"})
    assert hero_matches(store, "50", detail, {"1": {"best_heroes": ["50"]}}) == (["1", "2", "3"], set())
    for invalid in (None, 2, 4):
        detail["augments"][0]["overall_rank"] = invalid
        assert top_augments(store, "50", detail) == []


def test_same_day_hero_list_without_portraits_still_marks_hero_top_three(store, monkeypatch):
    hid = "50"
    ids = store.hero_rank()[hid]["top_augments"]
    monkeypatch.setattr(store, "augment_rank", lambda: {})
    rows = store.recommend(hid, ids)
    assert [row["match"] for row in rows] == ["英雄前三"] * 3
    assert sum(row["preferred"] for row in rows) == 1
