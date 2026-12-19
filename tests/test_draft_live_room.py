"""Synthetic five-player draft, six bench champions, and an out-of-date gameflow."""
from dataclasses import replace
import json
import time
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt

from haikesi import draft_chat, game
from haikesi.draft_overlay import draft_rates
from haikesi.vision import window as win
from test_draft_chat import scenario, store
from test_draft_chat_ui import selection, ui


@pytest.fixture
def red(scenario, monkeypatch):
    now = 1800000000000
    monkeypatch.setattr(time, "time", lambda: now/1000)
    f = scenario
    f.lobby.update(gameId=101, isSpectating=False, isCustomGame=False, benchEnabled=True,
                   benchChampions=[{"championId": i} for i in (711, 523, 32, 34, 3, 11)],
                   timer=dict(phase="FINALIZATION", internalNowInEpochMs=now-18000,
                              adjustedTimeLeftInPhase=21967))
    for row, hid in zip(f.lobby["myTeam"], (145, 498, 99, 6, 50)):
        row.update(championId=hid)
    return f


@pytest.mark.parametrize("flow,mode", [(100, 2400), (101, 2400), (101, 2410), (0, 2400)])
def test_six_bench_five_players_one_verified_room(red, store, flow, mode):
    red.game_id = flow
    red.lobby["queueId"] = mode
    state = red.initial = red.client.poll()
    assert state.game_id == "101" and state.hero_id == "145"
    assert draft_chat.ready(state) and len(state.draft_seats) == 5
    badges = draft_rates(state, store.hero_rank())
    assert [b.hero for b in badges] == "145 498 99 6 50 711 523 32 34 3 11".split()
    assert all(b.rate.endswith("%") for b in badges) and badges[0].mine
    result = red.send(store)
    assert len(red.posts) == 1 and result.receipt == "retained"
    assert result.valid_count == 5 and "卡莎" in result.detail and "卡莎" not in result.text
    assert len(result.text.split("\n")) == 5
    assert all(label in result.text for label in ("千里马", "上等马", "中等马", "下等马", "纯牛马"))


@pytest.mark.parametrize("count", [1, 3, 5])
def test_custom_client_poll_supports_one_three_and_five_players(red, store, count):
    red.lobby.update(queueId=3270, isCustomGame=True)
    red.lobby["myTeam"] = red.lobby["myTeam"][:count]
    red.lobby["benchChampions"] = [{"championId": i} for i in (711, 523, 32)]
    state = red.client.poll()
    badges = draft_rates(state, store.hero_rank())
    assert state.is_hex and state.custom_game and len(state.team_ids) == count
    assert [badge.hero for badge in badges] == [*state.team_ids, "711", "523", "32"]


def test_custom_client_poll_accepts_a_temporarily_missing_queue(red, store):
    red.lobby.update(queueId=None, isCustomGame=True)
    red.lobby["myTeam"] = red.lobby["myTeam"][:3]
    red.lobby["benchChampions"] = [{"championId": i} for i in (711, 523, 32)]
    state = red.client.poll()
    badges = draft_rates(state, store.hero_rank())
    assert state.is_hex and state.custom_game and state.queue_id is None
    assert len(badges) == 6


def test_match_client_poll_can_drop_queue_without_reclassifying_the_room(red, store):
    red.lobby["queueId"] = 2400
    first = red.client.poll()
    assert len(draft_rates(first, store.hero_rank())) == 11
    red.lobby.pop("queueId")
    delayed = red.client.poll()
    assert delayed.game_id == first.game_id and delayed.queue_id is None
    assert delayed.draft_slots is not None
    # The controller keeps the first snapshot visible during this state gap.


@pytest.mark.parametrize("reason", ["expired", "future", "spectator", "other_queue", "custom",
                                    "missing_timer", "ambiguous", "other_room", "different_local"])
def test_conflicting_gameflow_requires_independent_active_room(red, store, reason):
    if reason == "expired":
        red.lobby["timer"]["internalNowInEpochMs"] -= 10000
    elif reason == "future":
        red.lobby["timer"]["internalNowInEpochMs"] += 30000
    elif reason == "spectator":
        red.lobby["isSpectating"] = True
    elif reason == "other_queue":
        red.lobby["queueId"] = 450
    elif reason == "custom":
        red.lobby["isCustomGame"] = True
    elif reason == "missing_timer":
        red.lobby.pop("timer")
    elif reason == "ambiguous":
        red.chat.append(dict(type="championSelect", id="draft-B"))
    elif reason == "other_room":
        red.chat[-1]["id"] = "draft-B"
    elif reason == "different_local":
        get = red.client._get
        def with_local(path):
            data = get(path)
            if path == "/lol-gameflow/v1/session":
                data["gameData"]["localPlayer"] = {"summonerId": 999}
            return data
        red.client._get = with_local
    red.initial = red.client.poll()
    if reason not in ("ambiguous", "other_room", "different_local"):
        assert not draft_rates(red.initial, store.hero_rank())
    assert not red.send(store).text and not red.posts


@pytest.mark.parametrize("reason", ["chat", "no_identity", "unconfirmed_seat"])
def test_display_survives_unverified_room_or_seats(red, store, reason):
    if reason == "chat":
        red.lobby["chatDetails"] = {}
    elif reason == "no_identity":
        red.lobby["myTeam"][1]["isAnonymous"] = True
    else:
        red.lobby["localPlayerCellId"] = -1
    red.initial = red.client.poll()
    assert len(draft_rates(red.initial, store.hero_rank())) == 11
    assert not red.send(store).text and not red.posts


@pytest.mark.parametrize("change", ["room", "stale", "flow", "spectator"])
def test_recheck_before_post(red, change):
    state = red.client.poll()
    assert draft_chat.ready(state)
    room = red.client.draft_conversation()
    if change == "room":
        red.lobby["chatDetails"]["multiUserChatId"] = "draft-B"
    elif change == "stale":
        red.lobby["timer"]["adjustedTimeLeftInPhase"] = 0
    elif change == "spectator":
        red.lobby["isSpectating"] = True
    else:
        red.game_id = 102
    with pytest.raises(game.DraftChanged):
        red.client.post_draft_report(room, draft_chat.chat_line(state, [None]*5, None, 50), lambda: True)
    assert not red.posts


def test_wait_diagnostics_and_recovery_are_private(ui, monkeypatch):
    c = ui.c
    c.draft_rates.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(c.draft_notice, "present", Mock())
    monkeypatch.setattr(win, "foreground_window", lambda: 999)
    monkeypatch.setattr(win, "client_rect", lambda _: win.Rect(0, 0, 1280, 720))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(win, "place_guide", Mock())
    state = replace(selection(), draft_slots=game.DraftSlots(tuple(selection().team_ids), ("32",)))
    c.events.game.emit(replace(state, draft_seats=(), draft_issue="draft_wait_seats"))
    c.report_key.callback()
    assert not ui.pending and len(c.draft_rates.badges) == 6
    c.events.game.emit(state)
    c.events.game.emit(state)
    assert len(ui.pending) == 1
    trace = c.report_status.path.read_text(encoding="utf8")
    events = [row["event"] for row in json.loads(trace)["events"]]
    assert "draft_wait_seats" in events and "rates_visible" in events and "draft_ready" in events
    assert state.draft_room not in trace and "fake-" not in trace
