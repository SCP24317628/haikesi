"""2.9.9 statistics in the static game panel. All observations are synthetic."""
from dataclasses import replace
import time
from unittest.mock import Mock, patch

import pytest

from haikesi import aramhex
from haikesi.app import pick_text
from haikesi.controller import Controller, present_offer
from haikesi.data import DataStore
from haikesi.pentakill import spell_names
from haikesi.presentation import hero_html
from haikesi.recognition import FrameContext
from haikesi.recommendation import recommend
from haikesi.runtime import resources, percent
from haikesi.vision.detector import Offer
from haikesi.vision.window import Rect
from test_controller import harness, FakeSignal


@pytest.fixture
def store(tmp_path):
    return DataStore(resources() / "tencent", tmp_path)


def _offer(ids):
    boxes = [(200 + 375*i, 430, 500 + 375*i, 475) for i in range(len(ids))]
    return Offer(ids, [""]*len(ids), [100]*len(ids), boxes)


def test_pure_bypasses_best_pick_and_preserves_confirmed_columns(store):
    cards, companion = [Mock() for _ in range(4)], Mock()
    ids = ["1030", "1045", "1337", "3081"]
    offer = _offer(ids)
    rect = Rect(0, 0, 1920, 1080)
    with patch.object(store, "augment_rank", side_effect=AssertionError("No global win rate")):
        present_offer(cards, store, "115", offer, (), rect, companion, pure_mode=True)
    companion.advise.assert_not_called()
    companion.record_choices.assert_called_once_with("115", ids)
    rows = [card.present.call_args.args[0] for card in cards]
    assert [row["id"] for row in rows] == ids
    assert not any(row["preferred"] or row["match"] or row.get("reroll") for row in rows)
    assert [(r["tier"], r["rank"]) for r in rows[:2]] == [("S", 1), ("S", 5)]
    assert rows[0]["holder_stats"]["games"] == 189068
    assert rows[0]["holder_stats"]["wins"] == 97019
    assert rows[0]["holder_stats"]["losses"] == 92049
    assert rows[0]["source"] == "腾讯101" and rows[0]["holder_source"] == "AramHex"
    assert rows[0]["stat_date"] == "2026-12-14" and rows[0]["holder_date"] == "2026-12-13"
    assert "51.31%" in rows[0]["reason"] and "48.10%" in rows[1]["reason"]
    assert rows[2]["holder_stats"] is None and "暂无" in rows[2]["reason"]
    offer.pending_columns = (False, True, False, False)
    present_offer(cards, store, "115", offer, (False, False, False, True), rect, companion, pure_mode=True)
    companion.record_choices.assert_called_with("115", ["1030", None, "1337", None])
    assert cards[1].present.call_args.args[0] == {"pending": True, "preferred": False, "id": None}
    cards[3].hide.assert_called_once()
    assert cards[3].present.call_count == 1
    for i in (0, 2):
        assert cards[i].present.call_args.args[0] == rows[i]


def test_pure_no_ranking_does_not_suppress_correct_hero_sample(store):
    with patch.object(store, "hero_detail", return_value={}):
        row = recommend(store, "115", ["1030"], pure_mode=True)[0]
    assert row["tier"] is row["rank"] is None
    assert "吉格斯" in pick_text(row)[1] and "51.31%" in pick_text(row)[2]
    for hid in (None, "999999"):
        rows = recommend(store, hid, ["1030", "3170", None], pure_mode=True)
        assert not any(row.get("holder_stats") for row in rows)
        assert all("%" not in "".join(pick_text(r)) for r in rows)


def test_skill_statistics_use_actual_keys_for_every_hero(store):
    keys = ["W", "R", "Q", "E"]
    with patch("haikesi.pentakill.priority_for", side_effect=AssertionError("No QWE heuristics")):
        for hid in store.heroes():
            expected = aramhex.pentakill_stats(hid)
            rows = recommend(store, hid, ["3171", "3173", "3170", "3172"], pure_mode=True)
            for row, key in zip(rows, keys):
                badge, name, detail = pick_text(row)
                assert badge == key and name == spell_names(hid)[key]
                assert row["skill_priority"] is None and row["rank"] is None and not row["preferred"]
                assert row["holder_stats"] == expected.get(key)
                if key not in expected:
                    assert "暂无" in detail
                else:
                    assert "持有胜率 " + percent(expected[key]["win_rate"]) in detail
                    assert ("小样本" in detail) == expected[key]["low_sample"]
                    assert f'{expected[key]["games"]:,}人次' in detail


def test_pure_skill_offers_are_not_recorded_as_normal_cards(store):
    companion = Mock()
    present_offer([Mock() for _ in range(3)], store, "50", _offer(["3170", "3171", "3172"]),
                  (), Rect(0, 0, 1920, 1080), companion, pure_mode=True)
    companion.advise.assert_not_called()
    companion.record_choices.assert_called_once_with("50", [])


def test_pure_offer_callback_uses_confirmed_hero_and_skips_advice(store):
    c = harness()
    c.pure_mode = True
    c.store = store
    c.active_hero = "115"
    c.companion = Mock()
    c.state = replace(c.state, phase="InProgress", in_game=True, hero_id="115")
    ctx = FrameContext(c.session_id(), 1, (0, 0, 1920, 1080), c.active_hero, time.monotonic())
    c.current_context = ctx
    c.vision.configure(ctx)
    signal = FakeSignal()
    ids = ["1030", "1045", "3081"]
    c.vision.publish(signal, ctx, (ctx, _offer(ids), ()))
    with patch("haikesi.controller.win.client_rect", return_value=Rect(*ctx.geometry)), \
         patch("haikesi.controller.win.is_foreground", return_value=True):
        Controller.on_offer(c, signal.packets[-1])
        c.active_hero = "51"
        Controller.on_offer(c, signal.packets[-1])
        # A queued reply from the previous game with the very same champion
        # must be discarded even before the next 100 ms capture tick.
        c.active_hero = "115"
        c.state = replace(c.state, game_id="next-game")
        Controller.on_offer(c, signal.packets[-1])
    c.companion.advise.assert_not_called()
    c.companion.record_choices.assert_called_once_with("115", ids)
    assert c.cards[0].present.call_count == 1
    assert c.cards[0].present.call_args.args[0]["holder_stats"]["wins"] == 97019
    assert c.cards[2].present.call_args.args[0]["id"] == "3081"


def test_guide_shows_source_exceptions_and_never_falls_back_to_editorial_data(store):
    with patch("haikesi.presentation.priority_for", side_effect=AssertionError("No QWE heuristics")):
        assert "首件装备合并了 16.23" in hero_html(store, "432", pure_mode=True)
        assert "暂无首件" in hero_html(store, "234", pure_mode=True)
        assert "暂无样本" in hero_html(store, "76", pure_mode=True)
        assert hero_html(store, "523", pure_mode=True).count("暂无样本") == 2
        with patch("haikesi.aramhex._snapshot", return_value={}):
            text = hero_html(store, "50", pure_mode=True)
            assert "暂无 AramHex" in text and "常规技能加点" in text
            assert "助手建议" not in text and "配装方案" not in text
            rows = recommend(store, "115", ["1030", "3170"], pure_mode=True)
            assert "暂无" in rows[0]["reason"] and rows[0]["tier"] == "S"
            assert "暂无" in pick_text(rows[1])[2]


def test_read_only_controller_never_manages_game_configs():
    c = harness()
    c.pure_mode = True
    c.settings = Mock()
    c.settings.get.return_value = ""
    with patch("haikesi.controller.win.find_game_window", return_value=None), \
         patch("haikesi.controller.threading.Thread", side_effect=AssertionError("No shop writes")):
        Controller.select_hero(c, "17")
        c.prepare_builds()
        Controller.on_game(c, replace(c.state, phase="InProgress", in_game=True))
        Controller.on_game(c, replace(c.state, phase="Lobby", in_game=False, hero_id=None))
        c.submit_cleanup()
    assert not c.build_writer.method_calls and not c.events.builds.packets


def test_read_only_shop_accepts_confirmed_match_without_filesystem_path():
    c = harness()
    c.pure_mode = True
    c.companion = Mock()
    c.companion.context.return_value = ({}, ["3081"])
    c.state = replace(c.state, game_root=None, phase="InProgress", in_game=True)
    rect = Rect(0, 0, 1920, 1080)
    ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", time.monotonic())
    c.current_context = ctx
    c.vision.configure(ctx)
    signal = FakeSignal()
    c.vision.publish(signal, ctx, ctx)
    with patch("haikesi.controller.win.client_rect", return_value=rect), \
         patch("haikesi.controller.win.is_foreground", return_value=True):
        Controller.on_shop_open(c, signal.packets[-1])
        c.shop_overlay.set_context.assert_called_once_with({}, ["3081"])
        c.shop_overlay.present.assert_called_once_with(c.store, "157", rect)
        c.state = replace(c.state, hero_id=None)
        Controller.on_shop_open(c, signal.packets[-1])
        assert c.shop_overlay.present.call_count == 1
