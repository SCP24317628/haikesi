"""Offline F7 from both gameflow sides to the fake all-chat receiver."""
from dataclasses import replace
from unittest.mock import Mock

import pytest
import requests

from haikesi import game, live, match_chat, report_clipboard
from haikesi.draft_stats import Stats
from haikesi.report_lines import opponent_lines, valid_opponent_line, valid_opponent_lines
from test_draft_chat import scenario
from test_f6_roundtrip import match
from test_match_seats import lobby
from test_report_clipboard import OWNER, COMMAND, SECRET, TEXT, sim, wide
from test_report_hotkey import keys, deliver

F7 = 0x76
HEROES = ("164", "555", "83", "122", "72")
EXPECTED = [
    "千里马 派克 | 海斗胜率60% | KDA 3.0",
    "上等马 德莱厄斯 | 海斗胜率60% | KDA 3.0",
    "中等马 卡蜜尔 | 海斗胜率60% | KDA 3.0",
    "下等马 斯卡纳 | 海斗胜率60% | KDA 3.0",
    "纯牛马 约里克 | 海斗胜率60% | KDA 3.0",
]


# The simulated client returns ten kills + assists and 7–11 deaths for users 5–9.
SENT = [
    "/all 千里马 派克 | 海斗胜率100% | KDA 1.4",
    "/all 上等马 德莱厄斯 | 海斗胜率100% | KDA 1.2",
    "/all 中等马 卡蜜尔 | 海斗胜率100% | KDA 1.1",
    "/all 下等马 斯卡纳 | 海斗胜率100% | KDA 1.0",
    "/all 纯牛马 约里克 | 海斗胜率100% | KDA 0.9",
]


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("use_selections", [False, True])
def test_poll_only_binds_visible_other_team_during_play(lobby, swap, use_selections):
    data, client = lobby.data, lobby.client
    other = data["teamOne"]
    if swap:
        data["teamOne"], data["teamTwo"] = data["teamTwo"], other
    if use_selections:
        data["playerChampionSelections"] = [
            dict(puuid=r["puuid"], championId=r.pop("championId")) for r in reversed(other)]
    for phase in ("ChampSelect", "GameStart", "Reconnect", "InProgress"):
        lobby.phase = phase
        state = client.poll()
        if phase != "InProgress":
            assert not state.opponent_seats
            assert not list(client.opponent_history(game.DraftSeat(0, "25", "fake-5", "105"), lambda: True))
    assert "fake-" not in repr(state)
    assert [s.hero for s in state.opponent_seats] == ["25", "26", "27", "28", "29"]
    first = state.opponent_seats[0]
    assert not list(client.draft_history(first, lambda: True))
    assert not list(client.opponent_history(state.match_seats[0], lambda: True))
    assert not list(client.opponent_history(first, lambda: False))
    client._read.assert_not_called()
    assert list(client.opponent_history(first, lambda: True))[0][0] == "fake-5"
    other[1]["isAnonymous"] = True
    assert not client.poll().opponent_seats
    assert not list(client.opponent_history(first, lambda: True))
    assert client._read.call_count == 1


def test_same_game_rosters_survive_a_short_client_field_gap(lobby):
    """A transient GameStart/Reconnect blank must not turn F7 into 0/5."""
    client, data = lobby.client, lobby.data
    initial = client.poll()
    assert len(initial.match_seats) == len(initial.opponent_seats) == 5
    saved = {key: data[key] for key in ("teamOne", "teamTwo", "playerChampionSelections")
             if key in data}
    # The real client briefly returns only game identity while rebuilding the
    # gameflow object. The same game ID is the proof that this is not a new
    # match, so the previously confirmed roster remains usable.
    data.clear()
    data.update(gameId=99, queueId=2400)
    delayed = client.poll()
    assert delayed.match_seats == initial.match_seats
    assert delayed.opponent_seats == initial.opponent_seats
    assert match_chat.opponents_ready(delayed)
    data.update(saved)


def test_opponent_snapshot_is_cleared_when_game_id_changes(lobby):
    client, data = lobby.client, lobby.data
    initial = client.poll()
    assert initial.opponent_seats
    data["gameId"] = 100
    data.pop("teamOne")
    data.pop("teamTwo")
    changed = client.poll()
    assert not changed.match_seats and not changed.opponent_seats


def test_opponent_snapshot_is_not_reused_after_explicit_privacy_change(lobby):
    client, data = lobby.client, lobby.data
    initial = client.poll()
    assert initial.opponent_seats
    data["teamOne"][0]["isAnonymous"] = True
    changed = client.poll()
    assert not changed.opponent_seats


def test_empty_history_page_retries_before_reporting_zero_of_five(tmp_path, monkeypatch):
    from haikesi.data import DataStore
    from haikesi.runtime import resources

    store = DataStore(resources() / "tencent", tmp_path, client=object())
    allies = tuple(game.DraftSeat(i, hero, f"ally-{i}", str(100 + i))
                   for i, hero in enumerate(HEROES))
    enemies = tuple(game.DraftSeat(i + 10, hero, f"enemy-{i}", str(200 + i))
                    for i, hero in enumerate(HEROES))
    state = game.GameState(connected=True, phase="InProgress", hero_id=HEROES[0],
                           team_ids=list(HEROES), game_id="123456", queue_id=2400,
                           is_hex=True, in_game=True, match_seats=allies,
                           opponent_seats=enemies)
    monkeypatch.setattr(match_chat.LiveReader, "read", lambda self, hero: {
        "allies": list(HEROES[1:]), "enemies": list(HEROES)})
    calls = {}

    def history(client, seat, queue_id, limit, active, *, opponent=False, return_status=False):
        key = seat.summoner_id
        calls[key] = calls.get(key, 0) + 1
        if key == "200" and calls[key] == 1 and return_status:
            return None, "empty"
        result = Stats(limit, limit // 2, 2.5)
        return (result, "ok") if return_status else result

    monkeypatch.setattr(match_chat, "_one_history", history)
    result = match_chat.prepare_opponents(state, store, 50, object(), lambda: True)
    assert result.status == "" and result.valid_count == 5
    assert calls["200"] == 2 and all(calls[str(200 + i)] == 1 for i in range(1, 5))


@pytest.mark.parametrize("problem", ["hidden", "missing", "duplicate", "conflict", "bot", "spectator", "masked"])
def test_incomplete_opponents_do_not_break_allied_report(lobby, problem):
    data = lobby.data
    row = data["teamOne"][0]
    if problem == "hidden":
        data["playerChampionSelections"] = [dict(row)]
        row["nameVisibilityType"] = "HIDDEN"
    elif problem == "missing":
        data["teamOne"].pop()
    elif problem == "duplicate":
        row["championId"] = 26
    elif problem == "conflict":
        data["playerChampionSelections"] = [dict(row, championId=99)]
    elif problem == "bot":
        row["isBot"] = True
    elif problem == "masked":
        row.update(puuid="", summonerId=0, obfuscatedPuuid="masked")
    else:
        data["isSpectating"] = True
    state = lobby.client.poll()
    assert match_chat.ready(state) and not state.opponent_seats
    lobby.client._read.assert_not_called()


def test_order_reuses_score_then_existing_win_rate_and_kda_rules():
    rows = [Stats(50, 30, 3, score) for score in (2300, 4000, 1900, 2800, 2100)]
    text = opponent_lines(HEROES, rows, 50)
    assert text == "\n".join(EXPECTED) and valid_opponent_lines(text, HEROES)
    rows[0] = Stats(50, 29, 10)
    rows[2] = Stats(50, 31, 1)
    rows[4] = Stats(50, 30, 4)
    assert opponent_lines(HEROES, rows, 50).splitlines() == [
        "千里马 约里克 | 海斗胜率62% | KDA 1.0",
        "上等马 斯卡纳 | 海斗胜率60% | KDA 4.0",
        "中等马 派克 | 海斗胜率60% | KDA 3.0",
        "下等马 德莱厄斯 | 海斗胜率60% | KDA 3.0",
        "纯牛马 卡蜜尔 | 海斗胜率58% | KDA 10.0"]
    with pytest.raises(ValueError):
        opponent_lines(HEROES, [None, *rows[1:]], 50)


def test_custom_opponent_report_accepts_four_player_team():
    state = game.GameState(
        connected=True, phase="InProgress", hero_id="164",
        team_ids=["164", "555", "83", "122"], game_id="123456",
        queue_id=3270, is_hex=True, in_game=True, custom_game=True,
        match_seats=tuple(game.DraftSeat(i, h, f"ally-{i}", str(100 + i))
                           for i, h in enumerate(("164", "555", "83", "122"))),
        opponent_seats=tuple(game.DraftSeat(i, h, f"enemy-{i}", str(200 + i))
                             for i, h in enumerate(("25", "26", "27", "28"))),
    )
    assert match_chat.opponents_ready(state)
    rows = [Stats(50, 25, 3 - i * .2) for i in range(4)]
    text = opponent_lines([seat.hero for seat in state.opponent_seats], rows, 50)
    assert valid_opponent_lines(text, [seat.hero for seat in state.opponent_seats])
    assert len(text.splitlines()) == 4


@pytest.mark.parametrize("bad", [
    "千里马 派克", "千里马 派克 | 海斗胜率100%", "千里马 派克 | KDA 1.4",
    "千里马 派克 | 海斗胜率101% | KDA 1.4", "千里马 派克 | 海斗胜率60% | KDA -1.4",
    EXPECTED[0] + " | 海斗综合分3000", EXPECTED[0] + "\n/all hi", "/team " + EXPECTED[0],
])
def test_all_chat_requires_exact_stats_and_no_command(bad):
    assert not valid_opponent_line(bad)
    assert not valid_opponent_lines("\n".join([bad, *EXPECTED[1:]]), HEROES)


def test_opponent_long_name_and_kda_boundaries():
    ids = ("888", *HEROES[1:])
    text = opponent_lines(ids, [Stats(20, 20, 1000)] + [Stats(20, 0, -0.0)] * 4, 20)
    assert text.startswith("千里马 烈娜塔 · 戈拉斯克 | 海斗胜率100% | KDA 999+\n")
    assert text.count("海斗胜率0% | KDA 0.0") == 4
    assert valid_opponent_lines(text, ids) and all(map(valid_opponent_line, text.splitlines()))


@pytest.fixture()
def opposing(match, monkeypatch):
    m = match
    assert not m.c.opponent_key.registered
    assert not deliver(m.c.opponent_key, m.keys.ms, vk=F7)
    assert not m.work and not m.room.posts
    # These five fake histories have equal win rates and distinct KDA.
    seats = tuple(game.DraftSeat(i, h, f"user-{n}", str(500+n))
                  for i, (h, n) in enumerate(zip(HEROES, [7, 5, 9, 6, 8], strict=True)))
    m.state = replace(m.state, opponent_seats=seats)
    m.client._last = m.state
    snapshot = live._snapshot()
    snapshot["allPlayers"].extend(
        dict(summonerName=f"other{i}", championId=h, team="CHAOS")
        for i, h in enumerate(reversed(HEROES)))
    monkeypatch.setattr(live, "_snapshot", lambda: snapshot)
    m.enter()
    assert m.c.opponent_key.registered
    yield m
    assert not m.room.posts


def press(m):
    m.advance(251)
    ts = m.keys.ms
    m.keys.down.add(F7)
    assert deliver(m.c.opponent_key, ts, vk=F7)
    m.c.poll_guide_keys()
    m.advance(350)
    m.c.poll_guide_keys()
    m.keys.down.remove(F7)
    m.c.poll_guide_keys()
    assert deliver(m.c.opponent_key, ts, vk=F7)


@pytest.mark.parametrize("paste", [True, False])
@pytest.mark.parametrize("limit", [20, 50, 100])
def test_one_manual_press_emits_five_separate_all_lines(opposing, paste, limit):
    m, c = opposing, opposing.c
    if not paste:
        m.chat.clipboard.replace({TEXT: wide(SECRET), 2: b"image"})
    c.view.options["report_games"] = limit
    c.send_match_report(automatic=True, opponent=True)
    c.send_match_report(coach=True, opponent=True)
    assert not m.work
    press(m)
    assert c.match_request.opponent and not c.match_request.automatic
    assert not c.draft_intent and not c.countdown
    m.run("match-report")
    paths = [p for p in m.room.requests if "/matches?" in p]
    assert len(paths) == 5*((limit+19)//20)
    assert {p.split("/matches?")[0].split("/")[-1] for p in paths} == {f"user-{i}" for i in range(5, 10)}
    for _ in range(36):
        if not c.input_job:
            break
        m.step()
    m.advance(600)
    c.tick()
    assert m.chat.messages == SENT
    assert not m.chat.edit and not m.keys.down and not c.restore_job
    assert m.chat.pastes == (5 if paste else 0)
    assert m.chat.clipboard.content() == wide(SECRET)
    if not paste:
        assert not m.chat.clipboard.writes and m.chat.clipboard.content(2) == b"image"
    press(m)
    assert not m.work and not c.match_request and not c.draft_intent
    assert not c.match_cooldown and not c.match_coach_cooldown


@pytest.mark.parametrize("failure", ["timeout", "empty", 503])
def test_cold_history_retries_only_missing_player_and_sends_once(opposing, monkeypatch, failure):
    m = opposing
    get = m.room.get
    first = []

    def cold(url, **kwargs):
        if "/matches?begIndex=0&" in url:
            user = url.split("/matches?")[0].split("/")[-1]
            first.append(user)
            if user == "user-7" and first.count(user) == 1:
                if failure == "timeout":
                    raise requests.ReadTimeout()
                if failure == "empty":
                    return Mock(status_code=200, content=b"{}", json=lambda: {"games": {"games": []}})
                return Mock(status_code=failure, content=b"")
        return get(url, **kwargs)

    monkeypatch.setattr(m.room, "get", cold)
    press(m)
    m.run("match-report")
    assert sorted(first) == ["user-5", "user-6", "user-7", "user-7", "user-8", "user-9"]
    for _ in range(36):
        if not m.c.input_job:
            break
        m.step()
    m.advance(600)
    m.c.tick()
    assert m.chat.messages == SENT and not m.work and not m.c.match_request


@pytest.mark.parametrize("status,attempts", [(403, 1), (429, 1), (503, 2)])
def test_unavailable_history_never_sends_partial_report(opposing, monkeypatch, status, attempts):
    m = opposing
    get = m.room.get
    failed = Mock(return_value=Mock(status_code=status, content=b""))

    def missing(url, **kwargs):
        return failed() if "user-7/matches?" in url else get(url, **kwargs)

    monkeypatch.setattr(m.room, "get", missing)
    press(m)
    m.run("match-report")
    assert failed.call_count == attempts
    assert not m.c.input_job and not m.chat.messages and not m.c.match_request
    assert "4/5" in m.c.match_notice.present.call_args.args[0]


@pytest.mark.parametrize("change", ["cancel", "changed_game", "expired"])
def test_history_retry_requires_same_active_match(lobby, monkeypatch, change):
    client = lobby.client
    state = client.poll()
    client._read.side_effect = game._TransientLCUError()
    active = Mock(return_value=True)
    clock = Mock(return_value=0.)

    def pause(_seconds):
        if change == "cancel":
            active.return_value = False
        elif change == "changed_game":
            client._last = replace(state, game_id="200")
        else:
            clock.return_value = 6.

    monkeypatch.setattr(game, "time", Mock(monotonic=clock, sleep=pause))
    assert not list(client.opponent_history(state.opponent_seats[0], active))
    client._read.assert_called_once()


@pytest.mark.parametrize("issue", ["hidden", "stale", "bad-name", "other-game", "disabled", "tab", "conflict",
                                  "unresolved", "partial", "game-end", "changed-live", "focus", "typing"])
def test_never_publish_incomplete_or_unverified_ranking(opposing, monkeypatch, issue):
    m, c = opposing, opposing.c
    snap = live._snapshot()
    if issue == "hidden":
        m.room.private.add(8)
    elif issue == "bad-name":
        snap["allPlayers"][-1]["championId"] = "99"
    elif issue == "partial":
        snap["allPlayers"].pop()
    elif issue == "unresolved":
        snap["allPlayers"].append(dict(team="CHAOS"))
    elif issue == "game-end":
        snap["events"] = {"Events": [{"EventName": "GameEnd", "Result": "Win"}]}
    elif issue == "changed-live":
        m.room.on_read = lambda path: snap["allPlayers"][-1].update(championId="99")
    elif issue == "tab":
        m.keys.down.add(9)
    elif issue == "typing":
        c.chat_guard.editing = True
    elif issue == "conflict":
        m.keys.user.RegisterHotKey.side_effect = lambda _h, _i, _m, vk: vk != F7
        c.apply_settings()
        assert not c.opponent_key.registered and c.match_key.registered and c.match_coach_key.registered
        assert not deliver(c.opponent_key, m.keys.ms, vk=F7)
        c.opponent_key.callback()
        assert not m.work
        return
    press(m)
    if issue == "stale":
        c.observed_state = replace(m.state, opponent_seats=m.state.opponent_seats[::-1])
    elif issue == "other-game":
        c.observed_state = replace(m.state, game_id="999")
    elif issue == "focus":
        monkeypatch.setattr(match_chat.win, "foreground_window", lambda: 900)
    elif issue == "disabled":
        c.view.options["report_enabled"] = False
        c.apply_settings()
    if m.work:
        m.run("match-report")
    assert not c.input_job and not c.match_request and not m.chat.messages and m.chat.edit is None
    if issue not in ("hidden", "changed-live"):
        assert not any("/matches?" in p for p in m.room.requests)


def test_stop_midway_on_escape(opposing):
    m = opposing
    press(m)
    m.run("match-report")
    for _ in range(5):
        m.step()
    m.keys.down.add(0x1B)
    m.c.poll_guide_keys()
    m.keys.down.clear()
    m.advance(12000)
    m.c.tick()
    assert m.chat.messages == SENT[:1]
    assert not m.c.input_job and not m.work and not m.c.draft_intent


def test_channel_and_roster_cannot_be_overridden(opposing):
    m = opposing
    text = "\n".join(EXPECTED)
    req = match_chat.Request(m.state, (123,), 999, 50, opponent=True)
    for bad in (text + "\n", text.replace("派克", "奥恩"), text.replace("派克", "约里克"),
                text.replace("派克", "自定义昵称"), text.replace("千里马", "下等马"),
                text + "/team x", text.replace("派克", "派克 | KDA 3.8"), text.replace("\n", "\r\n")):
        with pytest.raises(ValueError):
            match_chat.submit(req, bad, lambda: True, OWNER)
    for bad in (replace(req, opponent=False), replace(req, coach=True), replace(req, automatic=True),
                replace(req, state=replace(m.state, phase="GameStart"))):
        with pytest.raises(ValueError):
            match_chat.submit(bad, text, lambda: True, OWNER)
    assert not m.chat.messages


def test_clipboard_never_switches_channels(sim):
    sim.replace({TEXT: wide(SECRET)})
    first = "/all " + EXPECTED[0]
    for command, other in ((first, COMMAND), (COMMAND, first)):
        lease = report_clipboard.open_report(OWNER, command)
        assert lease.current() and not lease.replace(other)
        assert sim.content() == wide(command)
        assert lease.restore() and sim.content() == wide(SECRET)
