from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, MagicMock

import pytest
import requests

from haikesi import game


HEROES = {"20": {"alias": "Nunu", "name": "努努和威朗普"}, "895": {"alias": "Nilah"}}
PLAYER = {"riotId": "local", "championName": "雪原双子",
          "rawChampionName": "game_character_displayname_Nunu"}


@pytest.mark.parametrize("active,players,expect", [
    ("local", [dict(PLAYER, riotId="other"), PLAYER], "20"),
    ("local", [dict(PLAYER, riotId=None, summonerName="local")], "20"),
    ("local", [dict(PLAYER, rawChampionName="Character_Nunu_Name")], "20"),
    ("local", [dict(PLAYER, rawChampionName="Character_Nunu_Name", championId=895)], None),
    ("local", [PLAYER, PLAYER], None),
    ("local", [dict(PLAYER, rawChampionName="unrelated_Nunu")], None),
    ("local", [dict(PLAYER, rawChampionName=None)], None),
    ("local", {"error": "unavailable"}, None),
    ("other", [PLAYER], None),
    ("", [PLAYER], None),
])
def test_read_only_live_champion_requires_unique_player(monkeypatch, active, players, expect):
    session = MagicMock()
    monkeypatch.setattr(game.requests, "Session", lambda: session)
    session.__enter__.return_value = session
    replies = []
    for value in (active, players):
        response = MagicMock(status_code=200, content=b"test")
        response.__enter__.return_value = response
        response.json.return_value = value
        replies.append(response)
    session.get.side_effect = replies
    assert game._live_hero(HEROES) == expect
    assert session.trust_env is False
    assert [c.args[0] for c in session.get.call_args_list] == [
        "https://127.0.0.1:2999/liveclientdata/activeplayername",
        "https://127.0.0.1:2999/liveclientdata/playerlist"]
    for call in session.get.call_args_list:
        assert call.kwargs["allow_redirects"] is False
        assert "auth" not in call.kwargs and max(call.kwargs["timeout"]) <= .5


def test_live_champion_failure_is_optional(monkeypatch):
    session = MagicMock()
    session.__enter__.return_value = session
    monkeypatch.setattr(game.requests, "Session", lambda: session)
    session.get.side_effect = requests.Timeout("unavailable")
    assert game._live_hero(HEROES) is None
    session.get.side_effect = None
    session.get.return_value.__enter__.return_value.status_code = 302
    assert game._live_hero(HEROES) is None
    assert session.get.call_count == 2


def test_midgame_resolver_does_not_overwrite_confirmed_selection_or_reuse_other_game(monkeypatch):
    resolver = game.LiveHeroResolver()
    state = game.GameState(connected=True, phase="InProgress", game_id="42", is_hex=True, in_game=True)
    read = Mock(side_effect=[None, "20", None, None, "20"])
    monkeypatch.setattr(game, "_live_hero", read)
    for ignored in (replace(state, is_hex=False), replace(state, phase="ChampSelect"),
                    replace(state, connected=False), replace(state, in_game=False)):
        assert resolver.resolve(ignored, 10, HEROES) is ignored
    assert resolver.resolve(state, 0, HEROES) is state
    read.assert_not_called()
    assert resolver.resolve(state, 10, HEROES).hero_id is None
    assert resolver.resolve(state, 10, HEROES).hero_id == "20"
    assert resolver.resolve(state, 10, HEROES).hero_id == "20"
    assert resolver.resolve(replace(state, connected=False), 10, HEROES).hero_id == "20"
    assert resolver.resolve(replace(state, hero_id="895"), 10, HEROES).hero_id == "895"
    assert read.call_count == 2 and state.hero_id is None
    assert resolver.resolve(replace(state, game_id="43"), 10, HEROES).hero_id is None
    assert resolver.resolve(state, 11, HEROES).hero_id is None
    assert resolver.resolve(state, 11, HEROES).hero_id == "20"
    resolver.resolve(game.GameState(), 0, HEROES)
    assert resolver.key is None and resolver.hero is None


@pytest.fixture
def client(tmp_path, monkeypatch):
    root = tmp_path / "Game"
    root.mkdir()
    (root / "League of Legends.exe").write_bytes(b"fixture")
    instance = game.GameClient(root)
    connection = game._Connection(12345, "private-token", tmp_path / "lockfile", root)
    monkeypatch.setattr(instance, "_discover", lambda: connection)
    yield instance
    instance.close()


def state_payload(phase="ChampSelect", hero=157, queue=2400, game_id=42):
    return {
        "/lol-gameflow/v1/gameflow-phase": phase,
        "/lol-gameflow/v1/session": {"gameData": {"queue": {"id": queue}, "gameId": game_id}},
        "/lol-champ-select/v1/session": {"localPlayerCellId": 1, "myTeam": [
            {"cellId": 0, "championId": 17, "summonerId": 10},
            {"cellId": 1, "championId": hero, "summonerId": 11},
            {"cellId": 2, "championId": 0, "summonerId": 12}]},
    }


def install_payload(client, monkeypatch, values):
    monkeypatch.setattr(client, "_get", lambda route: values[route])


def test_selection_switch_and_confirmed_team_only(client, monkeypatch):
    values = state_payload()
    install_payload(client, monkeypatch, values)
    state = client.poll()
    assert state.connected and state.is_hex and not state.in_game
    assert state.hero_id == "157" and state.team_ids == ["17", "157"]
    values["/lol-champ-select/v1/session"]["myTeam"][1]["championId"] = 22
    assert client.poll().hero_id == "22"
    values["/lol-champ-select/v1/session"]["myTeam"][1]["championId"] = 0
    assert client.poll().hero_id is None


def test_selection_accepts_numeric_string_cell_zero_and_queue_from_selection(client, monkeypatch):
    payload = state_payload(queue=None)
    selection = payload["/lol-champ-select/v1/session"]
    selection.update(localPlayerCellId="0", queueId="2400")
    install_payload(client, monkeypatch, payload)
    state = client.poll()
    assert state.is_hex and state.hero_id == "17"
    payload["/lol-gameflow/v1/session"]["gameData"]["queue"]["id"] = 450
    assert not client.poll().is_hex
    selection["myTeam"][1]["cellId"] = "0"
    assert client.poll().hero_id is None


def test_loading_different_real_game_id_does_not_carry_old_hero(client, monkeypatch):
    install_payload(client, monkeypatch, state_payload(game_id=41))
    assert client.poll().hero_id == "157"
    install_payload(client, monkeypatch, state_payload(phase="GameStart", game_id=42))
    assert client.poll().hero_id is None


def test_no_local_seat_can_use_explicit_gameflow_champion(client, monkeypatch):
    payload = state_payload()
    payload["/lol-champ-select/v1/session"].pop("localPlayerCellId")
    payload["/lol-gameflow/v1/session"]["gameData"]["localPlayer"] = {"championId": "17"}
    install_payload(client, monkeypatch, payload)
    assert client.poll().hero_id == "17"


@pytest.mark.parametrize("queue", [None, 450, 1700, 9999, True, "unknown"])
def test_unknown_mode_never_enables_hex(client, monkeypatch, queue):
    install_payload(client, monkeypatch, state_payload(queue=queue))
    assert not client.poll().is_hex


@pytest.mark.parametrize("queue", [2400, 2410, 3270])
def test_supported_hex_queue_ids(client, monkeypatch, queue):
    install_payload(client, monkeypatch, state_payload(queue=queue))
    assert client.poll().is_hex


def test_hero_survives_real_game_id_after_selection(client, monkeypatch):
    install_payload(client, monkeypatch, state_payload(game_id=0))
    assert client.poll().hero_id == "157"
    install_payload(client, monkeypatch, state_payload(phase="InProgress", game_id=42))
    state = client.poll()
    assert state.game_id == "42" and state.hero_id == "157" and state.in_game


def test_disconnect_retains_in_game_until_confirmed_end(client, monkeypatch):
    install_payload(client, monkeypatch, state_payload())
    client.poll()
    install_payload(client, monkeypatch, state_payload(phase="InProgress"))
    client.poll()
    def fail(_route):
        raise game._LCUError("token must never reach user")
    monkeypatch.setattr(client, "_get", fail)
    broken = client.poll()
    assert broken.in_game and not broken.connected and broken.hero_id == "157"
    assert "token" not in broken.error
    install_payload(client, monkeypatch, state_payload(phase="EndOfGame"))
    ended = client.poll()
    assert ended.connected and not ended.in_game and ended.hero_id is None


def test_new_game_clears_previous_hero(client, monkeypatch):
    install_payload(client, monkeypatch, state_payload())
    client.poll()
    install_payload(client, monkeypatch, state_payload(phase="InProgress"))
    client.poll()
    install_payload(client, monkeypatch, state_payload(phase="InProgress", game_id=43))
    assert client.poll().hero_id is None


def test_lobby_can_have_no_session(client, monkeypatch):
    def get(route):
        if route.endswith("gameflow-phase"):
            return "Lobby"
        raise game._LCUError("not found")
    monkeypatch.setattr(client, "_get", get)
    state = client.poll()
    assert state.connected and state.phase == "Lobby" and not state.is_hex


def test_loopback_transport_is_get_allowlisted_no_proxy_no_redirect(client):
    client._connection = client._discover()
    response = Mock(status_code=200, content=b'"Lobby"')
    response.json.return_value = "Lobby"
    client._session.get = Mock(return_value=response)
    assert client._get("/lol-gameflow/v1/gameflow-phase") == "Lobby"
    args, kwargs = client._session.get.call_args
    assert args[0] == "https://127.0.0.1:12345/lol-gameflow/v1/gameflow-phase"
    assert kwargs["allow_redirects"] is False and kwargs["verify"] is False
    assert client._session.trust_env is False
    with pytest.raises(game._LCUError):
        client._get("https://example.com/steal")
    with pytest.raises(game._LCUError):
        client._get("/lol-item-sets/v1/item-sets")
    assert client._session.get.call_count == 1


def test_redirect_and_exception_do_not_expose_credentials(client):
    client._connection = client._discover()
    client._session.get = Mock(side_effect=requests.ConnectionError("private-token in exception"))
    with pytest.raises(game._LCUError) as caught:
        client._get("/lol-gameflow/v1/gameflow-phase")
    assert "private-token" not in str(caught.value)
    client._session.get = Mock(return_value=Mock(status_code=302, content=b""))
    with pytest.raises(game._LCUError):
        client._get("/lol-gameflow/v1/gameflow-phase")


def test_discovery_validates_lockfile_and_executable(tmp_path, monkeypatch):
    root = tmp_path / "Game"
    root.mkdir()
    (root / "League of Legends.exe").write_bytes(b"fixture")
    lcu = tmp_path / "LeagueClient"
    lcu.mkdir()
    lockfile = lcu / "lockfile"
    lockfile.write_text(f"LeagueClient:{os.getpid()}:12345:secret:https")
    monkeypatch.setattr(game, "detect_paths", lambda: [root])
    client = game.GameClient(root)
    connection = client._discover()
    assert connection.root == root and connection.port == 12345
    assert "secret" not in repr(connection)
    lockfile.write_text(f"LeagueClient:{os.getpid()}:12345:secret:http")
    assert client._discover() is None
    assert game._game_root(tmp_path / "invalid") is None
    assert game._game_root(lcu) == root
    client.close()


def test_accept_ready_check_uses_only_current_lcu_action(client, monkeypatch):
    calls = []
    monkeypatch.setattr(client, "_get", lambda route: {
        "state": "InProgress", "playerResponse": "None"
    } if route == "/lol-matchmaking/v1/ready-check" else None)
    monkeypatch.setattr(client, "_write", lambda route, payload=None: calls.append((route, payload)))
    assert client.accept_ready_check()
    assert calls == [("/lol-matchmaking/v1/ready-check/accept", None)]


def test_accept_ready_check_does_not_repeat_an_accepted_prompt(client, monkeypatch):
    monkeypatch.setattr(client, "_get", lambda route: {
        "state": "InProgress", "playerResponse": "Accepted"
    })
    write = Mock()
    monkeypatch.setattr(client, "_write", write)
    assert not client.accept_ready_check()
    write.assert_not_called()


def test_malformed_lcu_response_returns_safe_disconnected(client, monkeypatch):
    values = state_payload()
    values["/lol-gameflow/v1/session"] = {"gameData": ["bad"]}
    install_payload(client, monkeypatch, values)
    assert not client.poll().connected


def test_disconnected_game_exits_only_after_confirmed_process_absence(client, monkeypatch):
    install_payload(client, monkeypatch, state_payload(phase="InProgress"))
    client.poll()
    monkeypatch.setattr(client, "_discover", lambda: None)
    client._connection = None
    clock = [100.0]
    monkeypatch.setattr(game.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(game, "_game_process_running", lambda: False)
    assert client.poll().in_game
    clock[0] += 14
    assert client.poll().in_game
    clock[0] += 2
    assert not client.poll().in_game
    assert client._last.hero_id is None


@pytest.mark.parametrize("process_state", [True, None])
def test_active_or_unknown_process_keeps_match_during_lcu_loss(client, monkeypatch, process_state):
    install_payload(client, monkeypatch, state_payload(phase="InProgress"))
    client.poll()
    monkeypatch.setattr(client, "_discover", lambda: None)
    client._connection = None
    monkeypatch.setattr(game, "_game_process_running", lambda: process_state)
    client._game_missing_since = -1000
    assert client.poll().in_game
    assert client._game_missing_since is None


@pytest.fixture
def process_install(tmp_path):
    root = tmp_path / "Game"
    root.mkdir()
    (root / "League of Legends.exe").write_bytes(b"test-game")
    client_dir = tmp_path / "LeagueClient"
    client_dir.mkdir()
    executable = client_dir / "LeagueClientUx.exe"
    executable.write_bytes(b"test-client")
    (client_dir / "lockfile").write_bytes(b"")
    process = Mock()
    process.cmdline.return_value = [str(executable), "--app-port=23456", "--remoting-auth-token=test-secret"]
    return root, executable, process


def test_empty_tencent_lockfile_falls_back_to_validated_process(process_install, monkeypatch):
    root, exe, process = process_install
    monkeypatch.setattr(game, "detect_paths", lambda: [root])
    monkeypatch.setattr(game, "_candidate_processes", lambda names: [(process, "leagueclientux.exe", exe)])
    instance = game.GameClient(root)
    found = instance._discover()
    assert found is not None and found.port == 23456 and found.root == root
    assert found.lockfile is None and "test-secret" not in repr(found)
    assert (exe.parent / "lockfile").read_bytes() == b""
    instance.close()


@pytest.mark.parametrize("arguments", [
    ["--riotclient-app-port=12345", "--riotclient-auth-token=test-secret"],
    ["--app-port=0", "--remoting-auth-token=test-secret"],
    ["--app-port=65536", "--remoting-auth-token=test-secret"],
    ["--app-port=https://example.com", "--remoting-auth-token=test-secret"],
    ["--app-port=23456", "--app-port=23457", "--remoting-auth-token=test-secret"],
    ["--app-port=23456", "--remoting-auth-token="],
    ["--app-port=23456", "--remoting-auth-token=contains\nnewline"],
    ["--app-port=23456", "--remoting-auth-token=test-secret", "--remoting-auth-token=different"],
])
def test_invalid_or_riot_credentials_not_used(process_install, monkeypatch, arguments):
    root, exe, process = process_install
    process.cmdline.return_value = arguments
    monkeypatch.setattr(game, "_candidate_processes", lambda names: [(process, "leagueclientux.exe", exe)])
    assert game._process_connection(root) is None


@pytest.mark.parametrize("argument_form", [
    ["--app-port", "23456", "--remoting-auth-token", "test-secret"],
    ['--app-port="23456"', '--remoting-auth-token="test-secret"'],
])
def test_process_credential_flag_forms(process_install, monkeypatch, argument_form):
    root, exe, process = process_install
    process.cmdline.return_value = argument_form
    monkeypatch.setattr(game, "_candidate_processes", lambda names: [(process, "leagueclientux.exe", exe)])
    assert game._process_connection(root).port == 23456


@pytest.mark.parametrize("bad_name", ["leagueclientuxrender.exe", "riotclientservices.exe", "another.exe"])
def test_unapproved_process_not_asked_for_commandline(process_install, monkeypatch, bad_name):
    root, exe, process = process_install
    monkeypatch.setattr(game, "_candidate_processes", lambda names: [(process, bad_name, exe)])
    assert game._process_connection(root) is None
    process.cmdline.assert_not_called()


def test_other_install_root_never_reads_credentials(process_install, monkeypatch, tmp_path):
    root, exe, process = process_install
    other = tmp_path / "different-install" / "Game"
    other.mkdir(parents=True)
    (other / "League of Legends.exe").write_bytes(b"other")
    monkeypatch.setattr(game, "_candidate_processes", lambda names: [(process, "leagueclientux.exe", exe)])
    assert game._process_connection(other) is None
    process.cmdline.assert_not_called()


def test_window_owner_discovery_survives_incomplete_process_enumeration(process_install, monkeypatch):
    _, exe, process = process_install
    process.name.return_value = "LeagueClientUx.exe"
    process.exe.return_value = str(exe)
    monkeypatch.setattr(game, "_windows_processes", lambda names: None)
    monkeypatch.setattr(game, "_window_processes", lambda: [(123, "leagueclientux.exe")])
    monkeypatch.setattr(game.psutil, "Process", lambda pid: process)
    monkeypatch.setattr(game.psutil, "process_iter", lambda attrs: iter(()))
    candidates = list(game._candidate_processes(game._AUTH_CLIENT_NAMES))
    assert candidates == [(process, "leagueclientux.exe", exe)]


def test_known_game_window_means_in_game_despite_incomplete_snapshot(monkeypatch):
    monkeypatch.setattr(game, "_windows_processes", lambda names: None)
    monkeypatch.setattr(game, "_window_processes", lambda: [(123, "league of legends.exe")])
    assert game._game_process_running() is True


@pytest.mark.skipif(os.name != "nt", reason="Windows native snapshot semantics")
def test_incomplete_windows_snapshot_never_proves_game_exit(monkeypatch):
    monkeypatch.setattr(game, "_windows_processes", lambda names: None)
    monkeypatch.setattr(game, "_window_processes", lambda: [])
    assert game._game_process_running() is None
