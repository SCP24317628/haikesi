"""Offline round replay with independent synthetic detector batches and local data."""
from dataclasses import replace
from itertools import product

import pytest

from haikesi.data import DataStore
from haikesi.journal import Journal
from haikesi.rounds import RoundTracker
from haikesi.runtime import resources
from haikesi.tab_data import next_odds
from haikesi.vision.detector import Offer


KEY, HERO = ("fixture", "game-1"), "115"
SILVER = ("1007", "1022", "1025")
GOLD = ("1029", "3081", "3086")
PRISM = ("1030", "1045", "1048")
SKILLS = ("3170", "3171", "3172")


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("rounds"), client=object())


@pytest.fixture()
def tracker(store):
    tracker = RoundTracker(store)
    tracker.sync(KEY, HERO, [], {"level": 3})
    return tracker


def frame(ids, n, **kwargs):
    return Offer(list(ids), [""] * len(ids), [100] * len(ids), [None] * len(ids),
                 at=100 + n / 2, observation=n, **kwargs)


def deal(tracker, ids, n=1, key=KEY, hero=HERO):
    tracker.offer(key, hero, frame(ids, n))
    tracker.offer(key, hero, frame(ids, n + 1))


def test_grant_is_retractable_and_specials_do_not_count(tracker, tmp_path):
    journal = Journal(tmp_path)
    journal.enter(KEY, HERO, True, False)
    journal.last_choices = list(PRISM)
    live = {"level": 3, "items": ["3081"], "gold": 2000}

    def sync():
        tracker.sync(journal.key, journal.hero, journal.picks, live)

    sync()
    assert tracker.picks == () and tracker.qualities == ()
    journal.change("1030")
    sync()
    assert tracker.picks == ("1030",) and tracker.qualities == ("prismatic",)
    journal.change("1030", remove=True)
    sync()
    assert tracker.picks == tracker.qualities == ()
    journal.live({"augments": ["3081"]})
    sync()
    assert tracker.picks == ("3081",) and tracker.qualities == ("gold",)
    journal.live({"augments": ["3081", "3171", "3176", "1045"]})
    sync()
    assert tracker.picks == ("3081", "1045") and tracker.qualities == ("gold",)
    deal(tracker, SKILLS)
    deal(tracker, SILVER, 4)
    assert tracker.qualities == ("gold",)


@pytest.mark.parametrize("ids", [SKILLS, SKILLS + ("3173",), ("3176", "3081", "1029"),
                                 GOLD[:2], GOLD[:2] + (None,), GOLD[:2] + ("999999",),
                                 GOLD[:2] + ("1029",), GOLD[:2] + ("1030",)])
def test_ambiguous_and_event_offers_cannot_establish_quality(tracker, ids):
    deal(tracker, ids)
    assert not tracker.qualities and tracker.picks == ()


@pytest.mark.parametrize("flag", ["group_changed", "pending_columns", "timed_out", "revoked", "hidden"])
def test_withdrawal_requires_two_fresh_observations(tracker, flag):
    tracker.offer(KEY, HERO, frame(PRISM, 1))
    mask = (False, True, False)
    if flag == "hidden":
        tracker.hide()
    elif flag == "revoked":
        tracker.offer(KEY, HERO, frame(PRISM, 2), revoked=mask)
    else:
        tracker.offer(KEY, HERO, frame(PRISM, 2, **{flag: True if flag == "group_changed" else mask}))
    tracker.offer(KEY, HERO, frame(PRISM, 3))
    assert tracker.qualities == ()
    tracker.offer(KEY, HERO, frame(PRISM, 4))
    assert tracker.qualities == ("prismatic",)


def test_cache_duplicates_old_frames_and_changed_groups_are_not_corroboration(tracker):
    row = frame(PRISM, 4)
    for seen in [row, row, replace(row, source="cache"), replace(row, at=103.),
                 frame(PRISM, 2), frame(GOLD, 5), frame(PRISM, 6), frame(PRISM, 25)]:
        tracker.offer(KEY, HERO, seen)
        assert tracker.qualities == ()
    tracker.offer(KEY, HERO, frame(PRISM, 26))
    assert tracker.qualities == ("prismatic",)


@pytest.mark.parametrize("chosen", ["1030", "1045", "1029"])
def test_reroll_or_upgraded_selection_never_replaces_observed_quality(tracker, chosen):
    deal(tracker, PRISM)
    assert tracker.picks == ()
    tracker.hide()
    deal(tracker, GOLD, 3)
    tracker.sync(KEY, HERO, [chosen], {"level": 4})
    assert tracker.picks == (chosen,) and tracker.qualities == ("prismatic",)
    tracker.sync(KEY, HERO, [], {"level": 6})
    assert tracker.picks == () and tracker.qualities == ("prismatic",)
    tracker.sync(KEY, HERO, [], {"level": 7})
    deal(tracker, GOLD, 5)
    deal(tracker, GOLD[:2] + ("1005",), 7)
    assert tracker.qualities == ("prismatic",)
    deal(tracker, SILVER, 9)
    assert tracker.qualities == ("prismatic", "silver")


def test_ambiguous_upgrade_cannot_be_reinterpreted_as_an_opening_grant(tracker):
    deal(tracker, GOLD[:2] + PRISM[:1])
    tracker.sync(KEY, HERO, ["1030"], {"level": 4})
    assert tracker.picks == ("1030",) and not tracker.qualities


def test_only_deals_can_advance_after_opening_and_at_most_four(tracker):
    tracker.sync(KEY, HERO, ["3081"], {"level": 3, "deaths": 0, "is_dead": False})
    for level in (4, 6, 7, 8):
        tracker.sync(KEY, HERO, ["3081", "1030"], {"level": level, "game_time": 380, "deaths": 0})
    deal(tracker, SILVER)
    assert tracker.qualities == ("gold",)
    tracker.sync(KEY, HERO, ["3081", "1030"], {"level": 8, "deaths": 1, "is_dead": True})
    assert tracker.qualities is None
    deal(tracker, SILVER, 3)
    assert tracker.qualities == ("gold", "silver")
    tracker.sync(KEY, HERO, ["3081"], {"level": 10, "is_dead": False})
    tracker.sync(KEY, HERO, ["3081"], {"level": 11, "is_dead": True})
    deal(tracker, PRISM + ("1058",), 5)
    assert tracker.qualities == ("gold", "silver", "prismatic")
    tracker.sync(KEY, HERO, ["3081"], {"level": 15, "deaths": 2})
    deal(tracker, GOLD, 7)
    tracker.sync(KEY, HERO, ["3081"], {"level": 18, "deaths": 6})
    deal(tracker, ("1001", "1004", "1006"), 9)
    assert tracker.qualities == ("gold", "silver", "prismatic", "gold")
    assert next_odds(tracker.qualities) is None


def test_live_gaps_and_late_start_never_invent_missing_qualities(tracker):
    tracker.reset()
    tracker.sync(KEY, HERO, ["1030", "1029"], {"level": 9})
    deal(tracker, GOLD)
    assert tracker.qualities is None and tracker.picks == ("1030", "1029")
    tracker.reset()
    tracker.sync(KEY, HERO, ["1030"], {"game_time": 30})
    tracker.sync(KEY, HERO, ["1030"], {})
    deal(tracker, GOLD)
    assert tracker.qualities == ("prismatic",)
    tracker.sync(KEY, HERO, ["1030"], {"level": 11})
    deal(tracker, SILVER, 4)
    assert tracker.qualities is None


def test_superfans_bonus_updates_held_cards_without_creating_a_fifth_round(tracker):
    picked = []
    for n, (level, ids) in enumerate([(3, GOLD), (7, SILVER), (11, PRISM),
                                      (15, ("1002", "1005", "1013"))]):
        tracker.sync(KEY, HERO, picked, {"level": level, "deaths": n})
        deal(tracker, ids, 2 * n + 1)
        picked.append(ids[0])
    normal = ("gold", "silver", "prismatic", "gold")
    assert tracker.qualities == normal
    for level in (19, 20, 21):
        tracker.sync(KEY, HERO, picked, {"level": level, "deaths": 5})
        assert tracker.qualities == normal and next_odds(normal) is None
    deal(tracker, ("1028", "1034", "1046"), 9)
    assert tracker.picks == tuple(picked)
    tracker.sync(KEY, HERO, picked + ["1028"], {"level": 21})
    assert tracker.picks == tuple(picked + ["1028"]) and tracker.qualities == normal
    tracker.sync(KEY, HERO, picked, {})
    assert tracker.picks == tuple(picked) and tracker.qualities == normal


@pytest.mark.parametrize("level", [19, 20, 21])
def test_overlevel_after_missed_fourth_never_backfills_from_bonus_or_old_snapshot(tracker, level):
    for i, (ordinary, cards) in enumerate([(3, GOLD), (7, SILVER), (11, PRISM)]):
        tracker.sync(KEY, HERO, [], {"level": ordinary})
        deal(tracker, cards, 2 * i + 1)
    assert tracker.qualities == ("gold", "silver", "prismatic")
    tracker.sync(KEY, HERO, [], {"level": 15})
    tracker.offer(KEY, HERO, frame(("1002", "1005", "1013"), 7))
    assert tracker.qualities == ("gold", "silver", "prismatic")
    tracker.sync(KEY, HERO, ["1029"], {"level": level, "game_time": 1})
    assert tracker.picks == ("1029",) and tracker.qualities is None
    deal(tracker, ("1002", "1005", "1013"), 8)
    tracker.sync(KEY, HERO, ["1029"], {"level": 18, "is_dead": True})
    deal(tracker, ("1002", "1005", "1013"), 10)
    assert tracker.qualities is None
    tracker.sync(("fixture", "game-2"), HERO, ["1045"], {"level": 3})
    assert tracker.qualities == ("prismatic",)


def test_kda_extra_card_does_not_advance_regular_rounds(tracker):
    tracker.sync(KEY, HERO, [], {"level": 6, "deaths": 0})
    deal(tracker, PRISM)
    tracker.sync(KEY, HERO, ["1045"], {"level": 6, "deaths": 0})
    deal(tracker, GOLD, 3)
    tracker.sync(KEY, HERO, ["1045", "3081"], {"level": 6, "deaths": 0})
    assert tracker.picks == ("1045", "3081") and tracker.qualities == ("prismatic",)
    tracker.sync(KEY, HERO, tracker.picks, {"level": 8, "deaths": 1})
    deal(tracker, SILVER, 5)
    assert tracker.qualities == ("prismatic", "silver")


def test_heartsteel_level_gain_does_not_replace_a_qualifying_death(tracker):
    tracker.sync(KEY, HERO, [], {"level": 6, "deaths": 0})
    deal(tracker, PRISM)
    tracker.sync(KEY, HERO, ["1045"], {"level": 6, "deaths": 0})
    tracker.sync(KEY, HERO, tracker.picks, {"level": 7, "deaths": 0})
    deal(tracker, GOLD, 5)
    assert tracker.qualities == ("prismatic",)
    tracker.sync(KEY, HERO, tracker.picks, {"level": 8, "deaths": 1})
    deal(tracker, SILVER, 7)
    assert tracker.qualities == ("prismatic", "silver")


def test_session_boundaries_and_stale_ocr(tracker):
    deal(tracker, GOLD)
    tracker.sync(KEY, HERO, ["3081"], {})
    tracker.sync(KEY, HERO, ["3081"], {"level": 4})
    assert tracker.qualities == ("gold",)
    tracker.sync(KEY, "145", [], {"level": 3})
    deal(tracker, GOLD, 6)
    assert tracker.picks == tracker.qualities == ()
    deal(tracker, SILVER, hero="145")
    assert tracker.qualities == ("silver",)
    tracker.sync(("fixture", "game-2"), "145", [], {"level": 3})
    deal(tracker, SILVER, 8, hero="145")
    assert tracker.picks == tracker.qualities == ()
    tracker.sync(None, None, ["1030"], {})
    assert tracker.qualities is None and tracker.picks == ()


def test_client_resolving_the_provisional_match_id_keeps_only_this_match(tracker):
    provisional, resolved = ("fixture", "local-3"), ("fixture", "555")
    tracker.sync(provisional, HERO, [], {"level": 3})
    deal(tracker, GOLD, key=provisional)
    tracker.sync(resolved, HERO, [], {"level": 4})
    assert tracker.qualities == ("gold",)
    tracker.sync(resolved, HERO, [], {"level": 7})
    deal(tracker, SILVER, 3, key=provisional)
    assert tracker.qualities == ("gold",)
    tracker.sync(("fixture", "556"), HERO, [], {"level": 3})
    assert tracker.qualities == ()


def test_every_known_path_reaches_conditional_odds_without_held_cards(store):
    pools = {}
    for aid, entry in store.augments().items():
        if aid not in (*SKILLS, "3173", "3176"):
            pools.setdefault(entry["rarity"], []).append(aid)
    paths = set()
    for path in product(("silver", "gold", "prismatic"), repeat=3):
        tracker = RoundTracker(store)
        for i, (quality, level) in enumerate(zip(path, [3, 7, 11])):
            tracker.sync(KEY, HERO, [], {"level": level, "deaths": i})
            deal(tracker, pools[quality][i * 3:i * 3 + 3], i * 2 + 1)
            assert tracker.qualities == path[:i + 1] and not tracker.picks
            assert abs(sum(next_odds(tracker.qualities)) - 100) <= .11
            paths.add(tracker.qualities)
    assert len(paths) == 39
