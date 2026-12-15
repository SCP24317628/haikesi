"""Hero-specific ratings and the two independent Tencent 101 leaderboards."""
from __future__ import annotations

import pytest

from haikesi.app import pick_text
from haikesi.data import DataStore, URLS, parse_augments
from haikesi.presentation import hero_html
from haikesi.recommendation import best_heroes, hero_matches, top_augments
from haikesi.runtime import resources


@pytest.fixture
def store(tmp_path):
    return DataStore(resources() / "tencent", tmp_path)


def test_icathia_name_survives_cache_refresh_and_defers_to_official_row(store):
    raw = [{"augmentID": 1319, "mode": "KIWI", "level": "kSilver", "name_cn": "升级：献祭"},
           {"augmentID": 393, "mode": "CHERRY", "level": "kPrismatic", "name_cn": "艾卡西亚的陷落"}]
    store._save("augments", raw, parse_augments(raw), URLS["augments"], checked_for="2026-12-14")
    cache = store.cache / "augments.json"
    before = cache.read_bytes()
    for current in (store, DataStore(store.bundled, store.cache)):
        titles = current.augments()
        assert titles["1361"]["name"] == "艾卡西亚的陷落" and titles["1361"]["rarity"] == "prismatic"
        assert "393" not in titles and titles["1319"]["name"] == "升级：献祭"
        assert "1361" not in current._resource("augments")["data"]
        assert cache.read_bytes() == before
    raw.append({"augmentID": 1361, "mode": "KIWI", "level": "kPrismatic", "name_cn": "官方新标题"})
    store._save("augments", raw, parse_augments(raw), URLS["augments"], checked_for="2026-12-14")
    assert store.augments()["1361"] == parse_augments(raw)["1361"]


def test_all_ranked_titles_present_and_icathia_only_uses_hero_statistics(store):
    dictionary = store.augments()
    assert store.augment_rank().keys() <= dictionary.keys()
    supported = missing = 0
    for hid in store.heroes():
        detail = {row["id"]: row for row in store.hero_detail(hid)["augments"]}
        assert detail.keys() <= dictionary.keys()
        row = store.recommend(hid, ["1361"])[0]
        assert row["known"] and row["name"] == "艾卡西亚的陷落"
        if "1361" in detail:
            supported += 1
            record = detail["1361"]
            assert row["rank"] == (record["overall_rank"] or record["rank"])
            assert row["tier"] == (record["overall_tier"] or record["tier"])
        else:
            missing += 1
            assert row["tier"] is row["rank"] is None
            assert pick_text(row)[1] == "暂无官方数据" and not row["preferred"]
    assert supported and missing


def test_hero_top_three_mirror_the_official_total_ranks(store):
    heroes = store.hero_rank()
    dictionary = store.augments()
    for hid, row in heroes.items():
        records = store.hero_detail(hid)["augments"]
        top = sorted((r["overall_rank"], r["id"]) for r in records if r["overall_rank"] in (1, 2, 3))
        assert [aid for rank, aid in top] == row["top_augments"], hid
        assert len(top) == 3 and all(aid in dictionary for rank, aid in top)


def test_bundled_leaderboards_match_tencent_and_sixth_portrait_is_excluded(store):
    assert store.metadata("augment_rank")["stat_date"] == "2026-12-14"
    assert store.hero_rank()["4"]["top_augments"] == ["2062", "3075", "1004"]
    page = hero_html(store, "4")
    assert page.index("英雄优选") < page.index("回响施放") < page.index("反冲") < page.index("回归基本功")
    board = store.augment_rank()
    assert best_heroes(board["3081"]) == ["119", "30", "136", "67", "22"]
    assert best_heroes(board["1353"]) == ["223", "36", "875", "50", "31"]
    assert "1353" not in hero_matches(store, "412", store.hero_detail("412"), board)[1]
    assert store.recommend("136", ["3081"])[0]["match"] == "最适配"


def test_one_round_winner_and_independent_list_labels(store):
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
