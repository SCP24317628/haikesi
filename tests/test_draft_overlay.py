"""Synthetic draft events and Qt rendering. No live client or chat is used."""
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from haikesi.data import DataStore
from haikesi.draft_overlay import draft_rates, draw_rates
from haikesi.game import DraftSlots, GameClient, GameState
from haikesi.runtime import percent, resources
from haikesi.vision import window as win
from test_draft_chat_ui import ui


@pytest.fixture(scope="module")
def ranks(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("rates"), client=object()).hero_rank()


def selection(team=("36",), bench=("54",), **overrides):
    state = GameState(True, "ChampSelect", "36", list(team), "demo", 2400, True,
                      draft_slots=DraftSlots(team, bench))
    return replace(state, **overrides)


def test_client_session_preserves_empty_slots_and_updates_with_no_chat(ranks):
    client = GameClient()
    client._connection = Mock(root=Path("."))
    draft = {"localPlayerCellId": 0, "myTeam": [{"cellId": 0, "championId": 36}],
             "benchChampions": [{"championId": 54}]}
    data = {"gameId": 42, "queue": {"id": 2400}}
    mock = {"/lol-gameflow/v1/gameflow-phase": "ChampSelect",
            "/lol-gameflow/v1/session": {"gameData": data}, "/lol-champ-select/v1/session": draft}
    with patch.object(client, "_get", side_effect=mock.__getitem__):
        state = client.poll()
        assert not state.draft_room and not state.draft_seats
        first, available = draft_rates(state, ranks)
        assert first.mine and first.hero == "36" and first.rate == percent(ranks["36"]["win"])
        assert available.bench and available.hero == "54" and available.rate == percent(ranks["54"]["win"])
        draft["myTeam"] = [{"cellId": 0, "championId": 54}, {"cellId": 1, "championId": 0},
                           {"cellId": 2, "championId": 51}]
        draft["benchChampions"] = [{"championId": 36}, None, {"championId": 115}]
        state = client.poll()
        assert state.team_ids == ["54", "51"] and state.bench_ids == ["36", "115"]
        a, b, c, d = draft_rates(state, ranks)
        assert [x.hero for x in (a, b, c, d)] == ["54", "51", "36", "115"]
        assert a.mine and not b.mine and b.y - a.y == 160 and d.x - c.x == pytest.approx(352/3)
        draft["benchEnabled"] = False
        assert draft_rates(client.poll(), ranks) == (a, b)
        draft["gameId"] = 43
        assert not draft_rates(client.poll(), ranks)
        draft.update(gameId=42, queueId=450)
        assert not draft_rates(client.poll(), ranks)
        draft["queueId"] = 2400
        mock["/lol-gameflow/v1/gameflow-phase"] = "GameStart"
        assert client.poll().draft_slots is None
    client.close()


@pytest.mark.parametrize("changes", [
    dict(connected=False), dict(phase="GameStart"), dict(phase="Lobby"), dict(in_game=True),
    dict(is_hex=False), dict(queue_id=450), dict(queue_id=None), dict(draft_slots=None),
])
def test_no_labels_for_other_or_uncertain_states(changes, ranks):
    assert not draft_rates(selection(**changes), ranks)
    if changes == {"queue_id": None}:
        assert draft_rates(selection(queue_id=None, is_hex=False), ranks, manual=True)
    else:
        assert not draft_rates(selection(**changes), ranks, manual=True)


@pytest.mark.parametrize("count", [1, 3, 5])
def test_custom_rooms_show_rates_for_every_confirmed_team_size(count, ranks):
    team = tuple(("36", "54", "51", "115", "17")[:count])
    state = selection(team=team, bench=("164",), queue_id=3270, custom_game=True)
    badges = draft_rates(state, ranks)
    assert [badge.hero for badge in badges] == [*team, "164"]
    assert all(badge.rate.endswith("%") for badge in badges)


def test_custom_room_with_transiently_missing_queue_keeps_rates(ranks):
    state = selection(team=("36", "54", "51"), bench=("164",), queue_id=None,
                      is_hex=True, custom_game=True)
    badges = draft_rates(state, ranks)
    assert [badge.hero for badge in badges] == ["36", "54", "51", "164"]


@pytest.mark.parametrize("value", [None, True, "52", -1, 100, float("nan")])
def test_missing_or_invalid_rate_has_no_fabricated_number(value):
    badges = draft_rates(selection(), {"36": {"win": value}})
    assert [b.rate for b in badges] == ["—", "—"]


@pytest.mark.parametrize("width,height", [(1024,576),(1266,702),(1280,720),(1600,900),
                                          (1920,1080),(2560,1440),(3840,2160)])
def test_roster_and_ten_bench_slots_do_not_cover_timer_or_each_other(width, height, ranks):
    app = QApplication.instance() or QApplication([])
    assert app
    state = selection(("51","115","36","17","50"), ("54","164","21","4","22","1","420","157","99","23"))
    rows = draft_rates(state, ranks)
    assert len(rows) == 15
    assert rows[2].mine and rows[2].bounds() == draft_rates(selection(), ranks)[0].bounds()
    canvas = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    with QPainter(canvas) as painter:
        draw_rates(painter, rows, width, height)
    for i, entry in enumerate(rows):
        rect = entry.bounds()
        assert all(not rect.intersects(other.bounds()) for other in rows[:i])
        assert entry.rate == percent(ranks[entry.hero]["win"])
        assert canvas.pixelColor(int(rect.center().x()*width/1280), int(rect.center().y()*height/720)).alpha()
        if entry.bench:
            assert rect.bottom() <= 71
        else:
            assert 43 < rect.left() and rect.right() <= 125
    assert not canvas.pixelColor(width//2, int(height*.12)).alpha()


def test_overlay_changes_immediately_without_chat_or_real_windows(ui, monkeypatch):
    c = ui.c
    overlay = c.draft_rates
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    active = Mock(return_value=999)
    geometry = Mock(return_value=win.Rect(-1280, 30, 1280, 720))
    monkeypatch.setattr(win, "foreground_window", active)
    monkeypatch.setattr(win, "client_rect", geometry)
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(win, "place_guide", Mock())
    c.view.options["report_enabled"] = False
    c.events.game.emit(selection())
    assert overlay.isVisible() and len(overlay.badges) == 2
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.target == (999, geometry.return_value)
    first = overlay.badges
    c.events.game.emit(selection(("54",), ("36",), hero_id="54"))
    assert [x.rate for x in overlay.badges] == [first[1].rate, first[0].rate]
    geometry.return_value = win.Rect(30,20,1600,900)
    c.tick()
    assert overlay.target == (999, geometry.return_value)
    active.return_value = 20
    c.tick()
    assert not overlay.isVisible() and not overlay.badges
    active.return_value = 999
    c.tick()
    assert overlay.isVisible()
    for attribute in ("paused", "overlays_hidden"):
        setattr(c, attribute, True)
        c.tick()
        assert not overlay.isVisible()
        setattr(c, attribute, False)
        c.tick()
        assert overlay.isVisible()
    # A quiet LCU poll in the same room must not blank the current rates.
    ui.clock.return_value += 2.1
    c.tick()
    assert overlay.isVisible() and overlay.badges
    # A new room with no confirmed slots clears the previous snapshot.
    c.events.game.emit(replace(selection(), game_id="101", draft_room="new-room",
                               queue_id=None, is_hex=False, draft_slots=None))
    c.tick()
    assert not overlay.isVisible() and not overlay.badges
    c.events.game.emit(selection())
    assert overlay.isVisible()
    c.events.game.emit(selection(phase="GameStart", in_game=True))
    assert not overlay.isVisible() and not ui.pending and not ui.worker.called and c.report_key not in ui.keys


def test_overlay_survives_queue_gap_and_short_reconnect_in_same_room(ui, monkeypatch):
    c = ui.c
    overlay = c.draft_rates
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(win, "foreground_window", Mock(return_value=999))
    monkeypatch.setattr(win, "client_rect", Mock(return_value=win.Rect(0, 0, 1280, 720)))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(win, "place_guide", Mock())
    first = selection()
    c.events.game.emit(first)
    assert overlay.isVisible() and len(overlay.badges) == 2

    # The active room remains identified by the game and chat room even when
    # the queue and current slot fields disappear for one poll.
    delayed = replace(first, queue_id=None, is_hex=False, draft_slots=None)
    c.events.game.emit(delayed)
    assert overlay.isVisible() and len(overlay.badges) == 2

    # A short disconnect with no identifiers still keeps the last same-room
    # snapshot.  A later confirmed room change is cleared by the controller.
    c.events.game.emit(GameState(connected=False, phase="ChampSelect"))
    assert overlay.isVisible() and len(overlay.badges) == 2
    c.events.game.emit(replace(first, game_id="101", draft_room="other-room",
                               queue_id=None, is_hex=False, draft_slots=None))
    assert not overlay.isVisible() and not overlay.badges


def test_custom_draft_rates_survive_a_quiet_lcu_poll_after_hero_lock(ui, monkeypatch):
    c = ui.c
    overlay = c.draft_rates
    overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(win, "foreground_window", Mock(return_value=999))
    monkeypatch.setattr(win, "client_rect", Mock(return_value=win.Rect(-1280, 30, 1280, 720)))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(win, "place_guide", Mock())
    state = selection(queue_id=3270, custom_game=True)
    c.events.game.emit(state)
    assert overlay.isVisible() and [badge.hero for badge in overlay.badges] == ["36", "54"]

    # A custom room can stop producing LCU events briefly after the first
    # champion is locked. Rates must remain available for the next selection.
    ui.clock.return_value += 8
    c.tick()
    assert overlay.isVisible() and [badge.hero for badge in overlay.badges] == ["36", "54"]

    next_pick = selection(queue_id=3270, custom_game=True, hero_id="54", team=("54",),
                          bench=("36",), game_id="demo")
    c.events.game.emit(next_pick)
    assert overlay.isVisible() and [badge.hero for badge in overlay.badges] == ["54", "36"]


@pytest.mark.parametrize("ui", [True], indirect=True)
def test_offline_profile_never_creates_a_client_overlay(ui):
    ui.c.events.game.emit(selection())
    assert ui.c.draft_rates is None
