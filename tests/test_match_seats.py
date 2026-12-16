"""Synthetic gameflow rosters only. No discovery, sockets, real processes or chat."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from haikesi import game


def roster(start=0):
    return [{"cellId": start+i, "summonerId": 100+start+i, "puuid": f"fake-{start+i}",
             "championId": 20+start+i} for i in range(5)]


@pytest.fixture()
def lobby(monkeypatch, tmp_path):
    monkeypatch.setattr(game.requests, "Session", MagicMock)
    client = game.GameClient()
    client._connection = SimpleNamespace(root=tmp_path)
    client._discover = Mock(side_effect=AssertionError("No real client discovery"))
    client._read = Mock(return_value={"games": {"games": [{"gameId": 100}]}})
    data = dict(gameId=99, queue={"id": 2400}, localPlayer={"summonerId": 102},
                teamOne=roster(5), teamTwo=roster())
    draft = dict(myTeam=roster(), localPlayerCellId=2, gameId=99, queueId=2400)
    state = SimpleNamespace(client=client, data=data, draft=draft, phase="InProgress")

    def read(route):
        return {"/lol-gameflow/v1/gameflow-phase": state.phase,
                "/lol-gameflow/v1/session": {"gameData": data},
                "/lol-champ-select/v1/session": draft}[route]

    client._get = read
    yield state
    client._session.post.assert_not_called()
    client.close()


@pytest.mark.parametrize("phase", ["GameStart", "Reconnect", "InProgress"])
@pytest.mark.parametrize("key", ["summonerId", "puuid"])
def test_join_in_progress_identifies_only_self_team_and_allows_history_in_play(lobby, phase, key):
    c, data = lobby.client, lobby.data
    lobby.phase = phase
    data["localPlayer"] = {key: data["teamTwo"][2][key]}
    data["playerChampionSelections"] = [
        {key: r[key], "championId": r.pop("championId")} for r in reversed(data["teamTwo"])]
    state = c.poll()
    assert state.hero_id == "22" and state.team_ids == ["20", "21", "22", "23", "24"]
    assert not state.draft_seats and "fake-" not in repr(state)
    assert [s.hero for s in state.match_seats] == state.team_ids
    assert not list(c.draft_history(game.DraftSeat(0, "25", "fake-5", "105"), lambda: True))
    assert not list(c.draft_history(state.match_seats[0], lambda: False))
    c._read.assert_not_called()
    result = list(c.draft_history(state.match_seats[0], lambda: True))
    assert bool(result) == (phase == "InProgress")
    assert c._read.call_count == int(phase == "InProgress")


@pytest.mark.parametrize("hidden", [dict(nameVisibilityType="HIDDEN"), dict(isAnonymous=True)])
def test_anonymous_not_recovered_from_selections_or_previous_roster(lobby, hidden):
    c, data = lobby.client, lobby.data
    initial = c.poll()
    data["playerChampionSelections"] = [dict(data["teamTwo"][1])]
    data["teamTwo"][1].update(hidden)
    seat = c.poll().match_seats[1]
    assert seat.hero == "21" and not (seat.summoner_id or seat.puuid)
    assert not list(c.draft_history(seat, lambda: True))
    assert not list(c.draft_history(initial.match_seats[1], lambda: True))
    c._read.assert_not_called()


@pytest.mark.parametrize("problem", ["short", "missing-hero", "duplicate-account", "duplicate-player",
                                    "ambiguous", "conflicting-team", "name-only", "missing-me", "wrong-hero",
                                    "selection-changed", "duplicate-hero", "wrong-queue", "no-queue", "no-game"])
def test_incomplete_ambiguous_or_conflicting_rosters_are_rejected(lobby, problem):
    data = lobby.data
    team = data["teamTwo"]
    if problem == "short":
        team.pop()
    elif problem == "missing-hero":
        team[0]["championId"] = 0
    elif problem == "duplicate-account":
        team[1]["puuid"] = team[0]["puuid"]
    elif problem == "duplicate-player":
        data["teamOne"][0]["summonerId"] = 102
    elif problem == "ambiguous":
        data["localPlayer"]["puuid"] = data["teamOne"][0]["puuid"]
    elif problem == "conflicting-team":
        data["localPlayer"]["puuid"] = "someone-else"
    elif problem == "name-only":
        data["localPlayer"] = {"summonerName": "Example", "championId": 22}
        team[2]["summonerName"] = "Example"
    elif problem == "missing-me":
        data.pop("localPlayer")
    elif problem == "wrong-hero":
        data["localPlayer"]["championId"] = 54
    elif problem == "selection-changed":
        data["playerChampionSelections"] = [dict(team[0], championId=41)]
    elif problem == "duplicate-hero":
        team[3]["championId"] = 24
    elif problem == "wrong-queue":
        data["queueId"] = 450
    elif problem == "no-queue":
        data.pop("queue")
    else:
        data.pop("gameId")
    assert not lobby.client.poll().match_seats
    lobby.client._read.assert_not_called()


def test_same_match_bridge_without_room_no_chat_permission_and_clears_at_end(lobby):
    c, data = lobby.client, lobby.data
    data.clear()
    data.update(gameId=99, queueId=2400)
    lobby.phase = "ChampSelect"
    draft = c.poll()
    assert not draft.draft_seats and not draft.draft_room
    assert len(draft.match_seats) == 5
    assert not list(c.draft_history(draft.match_seats[0], lambda: True))
    for phase in ("GameStart", "InProgress", "Reconnect", "InProgress"):
        lobby.phase = phase
        assert c.poll().match_seats == draft.match_seats
    lobby.phase = "EndOfGame"
    assert not c.poll().match_seats
    lobby.phase = "InProgress"
    assert not c.poll().match_seats


@pytest.mark.parametrize("problem", ["changed-game", "queue", "mismatch", "another-user", "wrong-hero",
                                    "moved-player", "missing-game", "no-game-id", "non-hex"])
def test_no_prior_roster_into_another_or_contradictory_session(lobby, problem):
    c, data = lobby.client, lobby.data
    lobby.phase = "ChampSelect"
    if problem == "mismatch":
        lobby.draft["gameId"] = 333
    if problem == "no-game-id":
        lobby.draft.pop("gameId")
        data.pop("gameId")
    c.poll()
    lobby.phase = "InProgress"
    data.clear()
    data.update(gameId=99, queueId=2400)
    if problem == "changed-game":
        data["gameId"] = 100
    if problem == "queue":
        data["queueId"] = 2410
    if problem == "non-hex":
        data["queueId"] = 450
    if problem == "missing-game":
        del data["gameId"]
    if problem == "another-user":
        data["localPlayer"] = {"summonerId": 101}
    if problem == "wrong-hero":
        data["localPlayer"] = {"championId": 30}
    if problem == "moved-player":
        data["teamOne"] = roster()
        data["teamOne"][3]["summonerId"] = 500
    assert not c.poll().match_seats
    data.clear()
    data.update(gameId=99, queueId=2400)
    assert not c.poll().match_seats


def test_history_ends_immediately_on_context_change(lobby):
    c = lobby.client
    state = c.poll()
    def change_mid_read(*args, **kwargs):
        c._last = replace(state, game_id="200")
        return {"games": [{"gameId": 1}]*20}
    c._read.side_effect = change_mid_read
    assert not list(c.draft_history(state.match_seats[1], lambda: True))
    assert c._read.call_count == 1


@pytest.mark.parametrize("reason", ["private-user", "masked-selection", "changed-queue", "disconnect"])
def test_stop_reusing_previous_players_on_privacy_or_context_change(lobby, monkeypatch, reason):
    c, data = lobby.client, lobby.data
    seat = c.poll().match_seats[0]
    if reason == "private-user":
        data["localPlayer"]["isAnonymous"] = True
    elif reason == "masked-selection":
        data.clear()
        data.update(gameId=99, queueId=2400, playerChampionSelections=[dict(isAnonymous=True)])
    elif reason == "changed-queue":
        data["queue"]["id"] = 2410
    elif reason == "disconnect":
        monkeypatch.setattr(game, "_game_process_running", lambda: None)
        c._get = Mock(side_effect=game._LCUError("offline fixture"))
    assert not c.poll().match_seats and not c._last.match_seats
    assert not list(c.draft_history(seat, lambda: True))
    c._read.assert_not_called()
