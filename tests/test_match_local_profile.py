"""Synthetic 2400/2410 gameflow without localPlayer. No discovery, real accounts or sockets."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.parse import urlsplit

import pytest
import requests

from haikesi import game


PROFILE = "/lol-summoner/v1/current-summoner"


def roster(start):
    return [dict(puuid=f"synthetic-{i}", summonerId=1000+i) for i in range(start, start+5)]


@pytest.fixture
def match(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected discovery, network or message")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(game.requests, "Session", MagicMock)
    monkeypatch.setattr(game.GameClient, "_discover", forbidden)
    monkeypatch.setattr(game, "_game_process_running", lambda: None)
    c = game.GameClient()
    c._connection = game._Connection(10101, "dummy", None, tmp_path)
    c._session.post.side_effect = forbidden
    data = dict(gameId=123456789101112, queue={"id": 2400}, teamOne=roster(0), teamTwo=roster(5),
                playerChampionSelections=[dict(puuid=f"synthetic-{i}", championId=20+i)
                                          for i in reversed(range(10))])
    f = SimpleNamespace(client=c, data=data, session=dict(gameData=data), phase="InProgress",
                        profile=dict(puuid="synthetic-7", summonerId="1007", gameName="not-an-identity"),
                        reads=[], now=100., after_profile=lambda: None, status=200)
    monkeypatch.setattr(game, "time", SimpleNamespace(monotonic=lambda: f.now))

    def read(url, **kwargs):
        parsed = urlsplit(url)
        assert parsed.netloc == "127.0.0.1:10101" and parsed.scheme == "https"
        assert not parsed.query and not parsed.fragment and not kwargs["allow_redirects"]
        route = parsed.path
        f.reads.append(route)
        status = 200
        if route == "/lol-gameflow/v1/gameflow-phase":
            data = f.phase
        elif route == "/lol-gameflow/v1/session":
            data = f.session
        elif route == "/lol-champ-select/v1/session":
            data = dict(queueId=2400, localPlayerCellId=7, gameId=f.data["gameId"],
                        myTeam=[dict(row, cellId=i, championId=i+20)
                                for i, row in enumerate(f.data["teamTwo"], 5)])
        elif route == PROFILE:
            f.after_profile()
            if f.status == "timeout":
                raise requests.Timeout("test-only private context")
            data, status = f.profile, f.status
        else:
            forbidden()
        return Mock(status_code=status, content=b"{}", json=Mock(return_value=deepcopy(data)))

    c._session.get.side_effect = read
    yield f
    c._session.post.assert_not_called()
    c.close()


@pytest.mark.parametrize("queue", [2400, 2410])
@pytest.mark.parametrize("key", ["puuid", "summonerId", "both"])
@pytest.mark.parametrize("position", [2, 7])
def test_profile_binds_current_local_seat_in_either_team_once(match, queue, key, position, capsys):
    f = match
    f.data["queue"]["id"] = queue
    profile = dict(puuid=f"synthetic-{position}", summonerId=1000+position)
    f.profile = profile if key == "both" else {key: profile[key]}
    first = 20 if position < 5 else 25
    for _ in range(4):
        current = f.client.poll()
        assert current.connected and current.hero_id == str(20 + position)
        assert current.team_ids == list(map(str, range(first, first+5)))
        assert [s.hero for s in current.match_seats] == current.team_ids
        assert current.queue_id == queue and not current.draft_seats
        assert "synthetic-" not in repr(current) and "synthetic-" not in repr(current.match_seats)
        f.now += 10
    assert f.reads.count(PROFILE) == 1
    assert "localPlayer" not in f.data
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("phase", ["Lobby", "ChampSelect", "GameStart", "Reconnect", "EndOfGame"])
def test_profile_lookup_only_during_active_play(match, phase):
    match.phase = phase
    assert match.client.poll().connected
    assert PROFILE not in match.reads


def test_verified_draft_roster_takes_priority_over_profile(match):
    match.phase = "ChampSelect"
    assert match.client.poll().match_seats
    match.phase = "InProgress"
    assert match.client.poll().hero_id == "27"
    assert PROFILE not in match.reads


def test_profile_binds_small_custom_team_when_local_player_is_missing(match):
    f = match
    f.data["queue"]["id"] = 3270
    f.data["isCustomGame"] = True
    f.session["isCustomGame"] = True
    f.data["teamOne"] = f.data["teamOne"][:3]
    f.data["teamTwo"] = f.data["teamTwo"][:3]
    players = [*f.data["teamOne"], *f.data["teamTwo"]]
    f.data["playerChampionSelections"] = [
        dict(puuid=row["puuid"], championId=20 + index)
        for index, row in enumerate(players)
    ]
    state = f.client.poll()
    assert state.connected and state.custom_game and state.queue_id == 3270
    assert state.hero_id == "25"
    assert state.team_ids == ["23", "24", "25"]
    assert [seat.hero for seat in state.match_seats] == state.team_ids
    assert f.reads.count(PROFILE) == 1
    assert "synthetic-" not in repr(state)


@pytest.mark.parametrize("case", ["custom", "wrong-queue", "unknown-queue", "conflict", "no-id",
                                  "session-custom", "data-custom", "empty", "hidden-local",
                                  "obfuscated-local", "anonymous-local", "explicit-conflict"])
def test_no_profile_for_unverified_or_explicitly_identified_player(match, case):
    f = match
    if case == "custom":
        f.data["queue"]["id"] = 3270
        f.data["isCustomGame"] = True
    elif case == "wrong-queue":
        f.data["queue"]["id"] = 450
    elif case == "unknown-queue":
        f.data.pop("queue")
    elif case == "conflict":
        f.data["queueId"] = 2410
    elif case == "no-id":
        f.data["gameId"] = 0
    elif case == "session-custom":
        f.session["isCustomGame"] = True
    elif case == "data-custom":
        f.data["gameType"] = "CUSTOM_GAME"
    elif case == "empty":
        f.data.update(teamOne=[], teamTwo=[])
    elif case == "hidden-local":
        f.data["localPlayer"] = dict(nameVisibilityType="HIDDEN")
    elif case == "obfuscated-local":
        f.data["localPlayer"] = dict(obfuscatedPuuid="private")
    elif case == "anonymous-local":
        f.data["localPlayer"] = dict(isAnonymous=True)
    else:
        f.data["localPlayer"] = dict(puuid="synthetic-2", summonerId=1007)
    assert not f.client.poll().match_seats
    assert PROFILE not in f.reads


@pytest.mark.parametrize("profile", [
    None, [], {}, {"gameName": "name", "championId": 27}, {"summonerId": 0},
    {"puuid": "current-summoner"}, {"puuid": "synthetic-7", "summonerId": 1002},
    {"puuid": "synthetic-7", "summonerId": "invalid"}, {"puuid": "not-in-game"},
    {"puuid": "synthetic-7", "isAnonymous": True},
    {"puuid": "synthetic-7", "nameVisibilityType": "HIDDEN"},
])
def test_unusable_profile_does_not_supply_a_guess_or_break_gameflow(match, profile):
    match.profile = profile
    state = match.client.poll()
    assert state.connected and not state.match_seats and state.hero_id is None
    assert match.reads.count(PROFILE) == 1


@pytest.mark.parametrize("issue", ["masked", "duplicated", "wrong-hero", "contradiction", "partial"])
def test_profile_does_not_bypass_roster_guards(match, issue):
    if issue == "masked":
        match.data["teamTwo"][2]["isAnonymous"] = True
    elif issue == "duplicated":
        match.data["teamOne"][3]["puuid"] = match.profile["puuid"]
    elif issue == "wrong-hero":
        match.data["localPlayer"] = dict(championId=28)
    elif issue == "contradiction":
        match.data["playerChampionSelections"][2]["summonerId"] = 999
    else:
        match.data["teamTwo"].pop()
    state = match.client.poll()
    assert state.connected and not state.match_seats


@pytest.mark.parametrize("change", ["phase", "match", "queue", "roster", "identity", "visibility", "custom"])
def test_racing_change_during_lookup_rejects_result(match, change):
    def change_during_get():
        if change == "phase":
            match.phase = "EndOfGame"
        elif change == "match":
            match.data["gameId"] += 1
        elif change == "queue":
            match.data["queue"]["id"] = 2410
        elif change == "roster":
            match.data["teamTwo"][0]["puuid"] = "replacement"
        elif change == "identity":
            match.data["localPlayer"] = dict(puuid="synthetic-2")
        elif change == "visibility":
            match.data["teamTwo"][2]["isAnonymous"] = True
        else:
            match.session["isCustomGame"] = True

    match.after_profile = change_during_get
    assert not match.client.poll().match_seats
    assert match.reads.count(PROFILE) == 1


@pytest.mark.parametrize("status", [403, 404, 500, "timeout"])
def test_unavailable_profile_has_cooldown_and_does_not_disconnect(match, status):
    match.status = status
    for _ in range(10):
        state = match.client.poll()
        assert state.connected and not state.match_seats and not state.error
        match.now += 1
    assert match.reads.count(PROFILE) == 1
    match.status = 200
    match.now += 6
    assert match.client.poll().hero_id == "27"
    assert match.reads.count(PROFILE) == 2


def test_changed_match_or_reconnect_does_not_inherit_previous_profile(match):
    assert match.client.poll().hero_id == "27"
    match.data["gameId"] += 1
    match.profile = {"puuid": "synthetic-2"}
    assert match.client.poll().hero_id == "22"
    assert match.reads.count(PROFILE) == 2
    connection = match.client._connection
    assert not match.client._disconnected().match_seats
    match.client._connection = connection
    assert match.client.poll().hero_id == "22"
    assert match.reads.count(PROFILE) == 3
