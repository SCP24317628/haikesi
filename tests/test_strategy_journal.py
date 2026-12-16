"""Offline advice and match history. Only bundled data and temporary saves are used."""
import json
from itertools import product

import pytest

from haikesi.data import DataStore
from haikesi.journal import Journal, stats
from haikesi.runtime import resources
from haikesi.strategy import CONFLICTS, LINKS, STYLES, Strategy, review


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("strategy"), client=object())


@pytest.fixture(scope="module")
def strategy(store):
    return Strategy(store)


def offer(*ids, tiers="AAA", ranks=(1, 2, 3)):
    """Comparable rows with the first card ranked highest by the source."""
    return [dict(id=aid, tier=tier, rank=rank, preferred=i == 0)
            for i, (aid, tier, rank) in enumerate(zip(ids, tiers, ranks, strict=True))]


def winners(rows):
    return [r["id"] for r in rows if r["preferred"]]


def test_all_heroes_keep_official_data_and_advice_is_separate(store, strategy):
    heroes = store.heroes()
    board = store.hero_rank()
    assert heroes and heroes.keys() <= board.keys()
    for hero in heroes:
        assert strategy.roles.get(hero), hero
        ids = board[hero]["top_augments"]
        rows = store.recommend(hero, ids)
        assert len(ids) == 3 and winners(rows) == [ids[0]], hero
        original = [row.copy() for row in rows]
        strategy.advise(rows, hero, [], [], {ids[0]: "block", ids[2]: "boost"})
        assert winners(rows) == [ids[2]], hero
        assert rows[0]["reroll"] and not rows[2]["reroll"], hero
        for row, source in zip(rows, original, strict=True):
            for key, value in source.items():
                if key != "preferred":
                    assert row[key] == value, (hero, key)


def test_curated_pairs_are_known_and_work_in_either_direction(store, strategy):
    cards = store.augments()
    for style in STYLES:
        assert set(style.cards) <= cards.keys(), style.name
    for rules, conflict in ((LINKS, False), (CONFLICTS, True)):
        for left, right, reason in rules:
            assert left | right <= cards.keys(), reason
            for a, b in product(left, right):
                for owned, candidate in ((a, b), (b, a)):
                    rows = offer("1007", candidate, "1105")
                    prefs = {candidate: "boost"} if conflict else {}
                    strategy.advise(rows, "99", [owned], [], prefs)
                    assert reason in rows[1]["note"], (owned, candidate)
                    assert rows[1]["reroll"] is conflict
                    assert bool(rows[1].get("conflict")) is conflict
                    assert winners(rows) == (["1007"] if conflict else [candidate])


def test_review_counts_distinct_picks_and_warns_once_before_combos():
    assert review(["1048", "1048"]) == []
    notes = review(["1048", "3123", "1048"])
    assert len(notes) == 2
    assert "技能暴击效果重叠" in notes[0]
    assert "暴击爆发流 × 2" in notes[1]


@pytest.mark.parametrize("preference,winner", [("star", "1007"), ("boost", "1011"), ("block", "1007")])
def test_favorite_is_only_a_label(strategy, preference, winner):
    rows = offer("1007", "1011", "1013")
    strategy.advise(rows, "99", [], [], {"1011": preference})
    assert winners(rows) == [winner]
    assert ("★" in rows[1]["note"]) == (preference == "star")
    assert rows[1]["reroll"] == (preference == "block")


def test_unblocking_card_removes_stale_conflict_and_reroll_hint(strategy):
    rows = offer("1007", "1011", "1013")
    strategy.advise(rows, "99", [], [], {"1007": "block"})
    assert winners(rows) == ["1011"] and rows[0]["conflict"] and rows[0]["reroll"]
    strategy.advise(rows, "99", [], [], {})
    assert winners(rows) == ["1007"] and not rows[0].get("conflict") and not rows[0]["reroll"]
    assert "屏蔽" not in rows[0]["note"]


def test_all_options_unfavorable_no_forced_pick(strategy):
    rows = offer("1041", "1011", "1058", tiers="ABC")
    strategy.advise(rows, "99", ["1041"], [], {"1041": "boost", "1011": "block", "1058": "star"})
    assert all(r["reroll"] for r in rows)
    assert "已记录" in rows[0]["note"]
    assert not winners(rows)


@pytest.mark.parametrize("aid,item", [("1041", "3084"), ("1037", "3107"), ("1037", "3504")])
def test_equipment_can_rescue_a_weak_card_when_role_alone_cannot(strategy, aid, item):
    for items in ([], [item]):
        rows = offer("1007", aid, "1011", tiers="BCC")
        strategy.advise(rows, "99", [], items, {})
        assert winners(rows) == ([aid] if items else ["1007"])
        assert rows[1]["reroll"] == (not items)
        assert ("装备契合" in rows[1]["note"]) == bool(items)


def test_role_and_style_without_a_mechanical_link_cannot_override_rank(strategy):
    rows = offer("1007", "1058", "1011")
    strategy.advise(rows, "99", [], [], {})
    assert winners(rows) == ["1007"] and "攻击特效" in rows[1]["reason"]
    rows = offer("1007", "1058", "1011", ranks=(1, 8, 9))
    strategy.advise(rows, "99", ["1068"], ["3003"], {})
    assert winners(rows) == ["1007"] and "同属无限技能流" in rows[1]["explanation"]
    assert "联动" not in rows[1]["note"]


@pytest.mark.parametrize("ids", [
    ["1048", "1058", None], ["1048", "1058", "1058"], ["1048", "1058", "999999"],
    ["1048", "1058"], ["1048", "1058", "1041", "1011", "1030"],
])
def test_preferences_cannot_revive_unconfirmed_offers(store, strategy, ids):
    rows = store.recommend("99", ids)
    assert not winners(rows)
    strategy.advise(rows, "99", ["1047"], ["3031"], {"1048": "boost"})
    assert not winners(rows)


def test_no_arbitrary_tiebreak_after_blocking_the_leader(strategy):
    rows = offer("1007", "1011", "1013", ranks=(1, 2, 2))
    strategy.advise(rows, "99", [], [], {"1007": "block"})
    assert not winners(rows)


@pytest.mark.parametrize("hero,ids,expected", [
    ("99", ["3170", "3171", "3172"], ["3172"]),
    ("50", ["3172", "3173", "3171", "3170"], ["3170"]),
    ("523", ["3170", "3171", "3172"], []),
    ("99", ["3170", "3171", "1048"], []),
])
def test_skill_rounds_bypass_all_ordinary_preferences(store, strategy, hero, ids, expected):
    rows = store.recommend(hero, ids)
    original = [r.copy() for r in rows]
    strategy.advise(rows, hero, expected, ["3031"], {aid: "block" if aid in expected else "boost" for aid in ids})
    assert winners(rows) == expected and rows == original


def test_save_only_contains_preferences_and_completed_anonymous_matches(tmp_path, monkeypatch):
    j = Journal(tmp_path)
    j.preferences.update({"1041": "star", "1030": "boost", "1004": "block"})
    j.enter(("private-install-path", "game-id"), "99", playing=True, enabled=True)
    j.last_choices = ["1030", "1041", "1004"]
    j.change("1030")
    j.live({"riotId": "player#private", "enemies": ["22"], "gold": 1200, "result": "win",
            "items": ["1004", "1004"], "augments": ["1041", "1030"]})
    j.save()
    path = tmp_path / "journal.json"
    assert json.loads(path.read_bytes()) == {"preferences": j.preferences, "history": []}
    monkeypatch.setattr("haikesi.journal.time.time", lambda: 1_800_000_000)
    j.finish(enabled=True)
    history = [{"hero": "99", "picks": ["1041", "1030"], "items": ["1004", "1004"],
                "result": "win", "at": 1_800_000_000}]
    assert json.loads(path.read_bytes()) == {"preferences": j.preferences, "history": history}
    restored = Journal(tmp_path)
    assert restored.history == history and restored.preferences == j.preferences
    assert restored.key is None and not restored.picks


def test_reconnect_preserves_selection_and_switching_games_flushes_only_once(tmp_path):
    j = Journal(tmp_path)
    j.enter("first", "99", playing=True, enabled=True)
    j.change("1030")
    j.change("1030")
    j.live({"augments": ["1058"], "items": ["3003"], "result": "win"})
    j.enter("first", "99", playing=False, enabled=True)
    j.live({"items": [], "gold": None, "augments": [], "result": ""})
    assert not j.history and j.played and j.items == ["3003"] and j.result == "win"
    j.change("1058", remove=True)
    assert j.picks == ["1058", "1030"]
    j.change("1030", remove=True)
    j.enter("first", "99", playing=True, enabled=True)
    j.last_choices = ["1048", "1041", "1011"]
    j.enter("second", "99", playing=True, enabled=True)
    assert not (j.picks or j.automatic or j.last_choices or j.items or j.result)
    j.finish(enabled=True)
    j.finish(enabled=True)
    j.live({"augments": ["1011"], "result": "loss"})
    j.change("1011")
    assert not j.picks and not j.result
    assert [(g["picks"], g["result"]) for g in Journal(tmp_path).history] == [([], ""), (["1058"], "win")]


def test_live_replacement_only_keeps_manual_supplements(tmp_path):
    j = Journal(tmp_path)
    j.enter("match", "51", True, True)
    j.change("1041")
    j.live({"augments": ["1045", "1092"]})
    j.live({"augments": ["1036", "1092"]})
    assert j.picks == ["1036", "1092", "1041"]


def test_hero_correction_discards_prior_context_and_verified_empty_inventory_clears_items(tmp_path):
    j = Journal(tmp_path)
    j.enter("game", "50", playing=True, enabled=True)
    j.live({"items": ["3003"], "augments": ["1030"]})
    j.enter("game", "99", playing=True, enabled=True)
    assert not j.history and not j.picks and not j.items
    j.live({"items": ["3084"]})
    j.live({"items": [], "gold": 0})
    j.finish(enabled=True)
    assert [(g["hero"], g["items"]) for g in j.history] == [("99", [])]


@pytest.mark.parametrize("hero,playing,enabled", [
    ("99", False, True), ("99", True, False), ("private-name#123", True, True),
    ("0", True, True), ("９９", True, True), (True, True, True),
])
def test_aborted_disabled_or_invalid_hero_games_are_discarded(tmp_path, hero, playing, enabled):
    j = Journal(tmp_path)
    j.enter("game", hero, playing=playing, enabled=enabled)
    j.change("1041")
    j.finish(enabled=enabled)
    assert not j.history and not j.picks and not j.path.exists()


def test_unknown_outcomes_count_as_games_but_never_as_losses(tmp_path):
    j = Journal(tmp_path)
    for i, (hero, result) in enumerate([("99", "win"), ("99", "loss"), ("99", ""), ("50", "unknown")]):
        j.enter(str(i), hero, playing=True, enabled=True)
        j.live({"result": result, "augments": ["1041" if hero == "99" else "1030"]})
        j.finish(enabled=True)
    saved = Journal(tmp_path)
    assert stats(saved.history, "hero") == {"99": (3, 1, 2), "50": (1, 0, 0)}
    assert stats(saved.history, "picks") == {"1041": (3, 1, 2), "1030": (1, 0, 0)}
    saved.history[0]["result"] = "win"
    saved.save()
    assert stats(Journal(tmp_path).history, "picks")["1030"] == (1, 1, 1)
    saved.history[0]["result"] = ""
    assert stats(saved.history, "picks")["1030"] == (1, 0, 0)


def test_invalid_entries_are_sanitized_before_resave(tmp_path):
    path = tmp_path / "journal.json"
    payload = {"account": "private", "preferences": {"1007": "star", "0": "boost", "22": [], "23": "junk"},
               "history": [None, {"hero": "player"}, {"hero": "099"}, {"hero": True},
                           {"hero": "99", "riotId": "private", "picks": ["1041", "1041", "x", "１", 7, False],
                            "items": "3003", "at": True, "result": "victory"}]}
    path.write_text(json.dumps(payload), encoding="utf-8")
    j = Journal(tmp_path)
    j.save()
    assert json.loads(path.read_bytes()) == {
        "preferences": {"1007": "star"},
        "history": [{"hero": "99", "picks": ["1041"], "items": [], "at": 0, "result": ""}],
    }


@pytest.mark.parametrize("raw", [b"{", b"[]", b'{"history":"bad","preferences":[]}',
                                  b'{"preferences":{"1007":"star"}}' + b" " * 1_000_000],
                         ids=["truncated", "non-object", "wrong-fields", "oversized"])
def test_bad_save_is_ignored_without_overwriting_it(tmp_path, raw):
    path = tmp_path / "journal.json"
    path.write_bytes(raw)
    j = Journal(tmp_path)
    assert not j.history and not j.preferences and path.read_bytes() == raw


def test_load_and_finish_keep_only_the_latest_300_games_and_bound_lists(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text(json.dumps({"history": [{"hero": "99", "at": i} for i in range(302, 0, -1)]}),
                    encoding="utf-8")
    j = Journal(tmp_path)
    assert len(j.history) == 300 and j.history[-1]["at"] == 3
    j.enter("new", "50", playing=True, enabled=True)
    ids = [str(i) for i in range(1000, 1020)]
    for aid in ids:
        j.change(aid)
    j.live({"items": ids})
    j.finish(enabled=True)
    games = Journal(tmp_path).history
    assert len(games) == 300 and games[-1]["at"] == 4
    assert games[0]["hero"] == "50" and games[0]["picks"] == games[0]["items"] == ids[:12]


def test_failed_save_retains_match_for_retry(tmp_path, monkeypatch):
    def unavailable(*args):
        raise PermissionError

    j = Journal(tmp_path)
    j.enter("game", "99", playing=True, enabled=True)
    with monkeypatch.context() as m:
        m.setattr("haikesi.journal.atomic_json", unavailable)
        j.finish(enabled=True)
    assert j.dirty and len(j.history) == 1 and not j.path.exists()
    j.save()
    assert not j.dirty and Journal(tmp_path).history == j.history


def test_effect_notes_cover_known_cards_and_missing_effects_use_hero_ranks(store, strategy):
    from haikesi.augment_tips import TIPS
    from haikesi.pentakill import SKILL_KEYS
    ranked = {a["id"] for h in store.heroes() for a in store.hero_detail(h)["augments"]}
    assert TIPS.keys() <= ranked and len(TIPS) >= 220
    assert not TIPS.keys() & SKILL_KEYS.keys()
    assert all(0 < len(tip) <= 13 for tip in TIPS.values())
    for aid in ranked:
        row = offer(aid, "1007", "1004")[0]
        row["rank_scope"] = "hero_rarity"
        strategy.advise([row], "unknown", [], [], {})
        assert row["reason"] and row["explanation"]
        assert "%" not in row["reason"] + row["explanation"]
        if aid not in TIPS:
            assert "同稀有度" in row["explanation"]


@pytest.mark.parametrize("pick,card,word", [
    ("1045", "1092", "灼烧可暴击"), ("1092", "2102", "灼烧可暴击"),
    ("1048", "3123", "重叠"), ("1004", "1344", "封印大招"), ("1011", "1004", "封印大招"),
    ("1068", "1058", "同属无限技能流"),
])
def test_reasons_identify_the_owned_card(store, strategy, pick, card, word):
    rows = offer("1007", card, "1047")
    strategy.advise(rows, "51", [pick], [], {})
    assert store.augments()[pick]["name"] in rows[1]["explanation"]
    assert word in rows[1]["explanation"]
    assert "胜率" not in rows[1]["reason"]


@pytest.mark.parametrize("item,card", [("3084", "1041"), ("3107", "1037"), ("3031", "1336"),
                                       ("3068", "1319"), ("6653", "1092"), ("223031", "1336")])
def test_reasons_identify_a_purchased_item(store, strategy, item, card):
    rows = offer("1007", card, "1047")
    strategy.advise(rows, "51", [], [item], {})
    name = store.items()[item]["name"]
    assert name in rows[1]["reason"] and name in rows[1]["explanation"]
    strategy.advise(rows, "51", [], [], {})
    assert "已买" not in rows[1]["explanation"]


def test_inapplicable_effect_is_not_described_as_a_combo(strategy):
    for aid, pick in (("1092", "1319"), ("1204", "1353"), ("1030", "2087"), ("1181", "1319")):
        rows = offer("1007", aid, "1047")
        strategy.advise(rows, "51", [pick], [], {})
        assert strategy.cards[pick]["name"] not in rows[1]["explanation"]


def test_known_unranked_offer_can_explain_effect_but_never_promote_it(store, strategy):
    from haikesi.app import pick_text
    ids = ["1045", "1092", "3123"]
    rows = store.recommend("51", ids)
    assert not rows[0]["rank"]
    strategy.advise(rows, "51", ["1092"], [], {"1045": "boost"})
    assert "易损" in rows[0]["explanation"] and "灼烧可暴击" in pick_text(rows[0])[-1]
    assert not rows[0]["tier"] and not winners(rows)
    rows = store.recommend(None, ids)
    strategy.advise(rows, None, [], [], {})
    assert not any(row.get("reason") or row["preferred"] for row in rows)
