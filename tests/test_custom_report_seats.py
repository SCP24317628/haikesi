"""Local synthetic custom matches only, with no client access or chat transport."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from haikesi import game
from haikesi.report_lines import format_lines


def roster(n):
    return [dict(cellId=5+i, puuid=f"dummy-{i}", summonerId=100+i, championId=10+i,
                 nameVisibilityType="VISIBLE") for i in range(n)]


@pytest.fixture
def draft(monkeypatch, tmp_path):
    monkeypatch.setattr(game.requests, "Session", MagicMock)
    c = game.GameClient()
    c._connection = game._Connection(12345, "fixture", None, tmp_path)
    c._discover = Mock(side_effect=AssertionError("No client discovery"))
    c._session.post.return_value.status_code = 201
    data = dict(gameId=1234, queue={"id": 3270})
    selection = dict(isCustomGame=True, myTeam=roster(1), localPlayerCellId=5, gameId=1234,
                     queueId=3270, benchEnabled=True, chatDetails={"multiUserChatId": "dummy-room"})
    f = SimpleNamespace(client=c, data=data, session={"gameData": data},
                        selection=selection, phase="ChampSelect", histories=[])

    def get(route):
        return {"/lol-gameflow/v1/gameflow-phase": f.phase,
                "/lol-gameflow/v1/session": f.session,
                "/lol-champ-select/v1/session": f.selection}[route]

    def read(route, **kwargs):
        if route == game._CHATS:
            return [dict(type="championSelect", id="dummy-room")]
        if route == "/lol-summoner/v1/summoners/100":
            return dict(summonerId=100, puuid="dummy-0")
        assert route.startswith("/lol-match-history/v1/products/lol/dummy-")
        f.histories.append(route)
        return {"games": {"games": [{"gameId": 100}]}}

    c._get, c._read = get, read
    yield f
    c._session.get.assert_not_called()
    c.close()


@pytest.mark.parametrize("suffix", ["\n2楼 战绩暂缺", "\n/team 2楼 战绩暂缺", "\r", "\t", "\0", "\u2028", "字"*220])
def test_wrong_number_of_floors_and_non_report_text_are_rejected(draft, suffix):
    c = draft.client
    c.poll()
    with pytest.raises(game.DraftChanged):
        c.post_draft_report(c.draft_conversation(), format_lines([None], 50) + suffix, lambda: True)
    c._session.post.assert_not_called()


def test_draft_room_does_not_accept_in_game_champion_header(draft):
    c = draft.client
    assert c.poll().draft_seats[0].hero == "10"
    with pytest.raises(game.DraftChanged):
        c.post_draft_report(c.draft_conversation(), "凯尔 单人不分档 | 战绩暂缺", lambda: True)
    c._session.post.assert_not_called()


@pytest.mark.parametrize("size", range(1, 6))
def test_custom_selection_and_game_history_allow_only_friendly_seats(draft, size):
    c = draft.client
    draft.selection["myTeam"] = roster(size)
    state = c.poll()
    assert state.custom_game and game.report_size_ok(state, size)
    assert state.draft_seats == state.match_seats and len(state.draft_seats) == size
    assert "dummy-" not in repr(state)
    for seat in state.draft_seats:
        assert list(c.draft_history(seat, lambda: True))
    assert len(draft.histories) == size
    body = format_lines([None] * size, 50)
    c.post_draft_report(c.draft_conversation(), body, lambda: True)
    c._session.post.assert_called_once()
    assert c._session.post.call_args.kwargs["json"] == {"type": "chat", "body": body}
    assert len(body.split("\n")) == size
    for phase in ("GameStart", "Reconnect", "InProgress"):
        draft.phase = phase
        playing = c.poll()
        assert playing.custom_game and playing.match_seats == state.draft_seats
        assert not playing.draft_seats and not c.draft_conversation()
        assert not list(c.draft_history(game.DraftSeat(0, "99", "not-a-team-member"), lambda: True))
        assert bool(list(c.draft_history(playing.match_seats[0], lambda: True))) == (phase == "InProgress")
    assert len(draft.histories) == size + 1


@pytest.mark.parametrize("queue,marker", [(3270, False), (3270, None), (3270, "true"), (3270, 1),
                                         (2400, True), (2410, True), (450, True)])
def test_smaller_roster_requires_both_custom_flag_and_queue(draft, queue, marker):
    draft.data["queue"]["id"] = queue
    draft.selection.update(queueId=queue, isCustomGame=marker)
    state = draft.client.poll()
    assert not state.custom_game and not game.report_size_ok(state, 1)
    assert not state.draft_seats and not state.match_seats
    assert draft.client.draft_conversation() is None


@pytest.mark.parametrize("count", [0, -1, 6, True, 1.0, "1", None])
def test_invalid_size_never_permits_history(count):
    assert not game.report_size_ok(game.GameState(queue_id=3270, custom_game=True), count)


@pytest.mark.parametrize("size", [0, 6])
def test_oversized_or_empty_custom_team(draft, size):
    draft.selection["myTeam"] = roster(size)
    state = draft.client.poll()
    assert not state.draft_seats and not state.match_seats


@pytest.mark.parametrize("change", [dict(isCustomGame=False), dict(queueId=2400), dict(gameId=888),
                                   dict(myTeam=roster(2)), dict(localPlayerCellId=7)])
def test_request_cannot_outlive_its_custom_selection(draft, change):
    c = draft.client
    assert c.poll().custom_game
    room = c.draft_conversation()
    draft.selection.update(change)
    with pytest.raises(game.DraftChanged):
        c.post_draft_report(room, format_lines([None], 50), lambda: True)
    c._session.post.assert_not_called()


@pytest.mark.parametrize("queue", [None, 0, "0", 3270, "3270"])
def test_only_same_real_match_can_bridge_missing_queue_and_teams(draft, queue):
    c = draft.client
    draft.data.pop("queue")
    draft.selection.pop("chatDetails")
    state = c.poll()
    assert state.match_seats and not state.draft_seats
    assert not list(c.draft_history(state.match_seats[0], lambda: True))
    draft.phase = "InProgress"
    draft.data.update(queueId=queue, queue={"id": queue})
    current = c.poll()
    assert current.queue_id == 3270 and current.custom_game and current.match_seats == state.match_seats
    draft.data["gameId"] += 1
    other = c.poll()
    assert not other.custom_game and not other.match_seats
    assert not list(c.draft_history(state.match_seats[0], lambda: True))
    assert not draft.histories


@pytest.mark.parametrize("change", ["missing-id", "changed-id", "changed-root", "ended", "hidden",
                                    "custom-false", "wrong-queue", "conflict", "bad-queue",
                                    "different-hero", "different-player", "other-local", "missing-self"])
def test_contradictions_cancel_same_match_reuse(draft, change):
    c = draft.client
    state = c.poll()
    if change == "ended":
        draft.phase = "EndOfGame"
        assert not c.poll().match_seats
    draft.phase = "InProgress"
    draft.data.update(queue={"id": 0}, queueId="0")
    if change == "missing-id":
        draft.data.pop("gameId")
    elif change == "changed-id":
        draft.data["gameId"] += 1
    elif change == "changed-root":
        c._connection.root = c._connection.root / "other"
    elif change == "hidden":
        draft.data["playerChampionSelections"] = [dict(isAnonymous=True)]
    elif change == "custom-false":
        draft.data["isCustomGame"] = False
    elif change == "wrong-queue":
        draft.data["queueId"] = 2400
    elif change == "conflict":
        draft.data.update(queue={"id": 450}, queueId=3270)
    elif change == "bad-queue":
        draft.data["queue"]["id"] = "invalid"
    elif change == "different-hero":
        draft.data["playerChampionSelections"] = [dict(summonerId=100, championId=55)]
    elif change == "different-player":
        draft.data["playerChampionSelections"] = [dict(summonerId=100, puuid="other", championId=10)]
    elif change == "missing-self":
        draft.data["playerChampionSelections"] = [dict(summonerId=999, championId=10)]
    elif change == "other-local":
        draft.data["localPlayer"] = dict(summonerId=666)
    assert not c.poll().match_seats
    assert not list(c.draft_history(state.match_seats[0], lambda: True))
    assert not draft.histories


@pytest.mark.parametrize("team_key", ["teamOne", "teamTwo", None])
@pytest.mark.parametrize("marker_location", ["session", "data"])
def test_restart_in_identified_custom_match_without_prior_data(draft, team_key, marker_location):
    draft.phase = "InProgress"
    getattr(draft, marker_location)["isCustomGame"] = True
    draft.data.update(localPlayer=dict(summonerId=100),
                      playerChampionSelections=[dict(summonerId=100, championId=10)])
    if team_key:
        draft.data[team_key] = [dict(summonerId=100)]
    state = draft.client.poll()
    assert state.custom_game and state.hero_id == "10"
    assert state.match_seats == (game.DraftSeat(0, "10", "", "100"),)
    assert list(draft.client.draft_history(state.match_seats[0], lambda: True))


@pytest.mark.parametrize("missing", ["queue", "custom-flag", "local-identity", "game-id", "hero"])
def test_restart_cannot_assume_a_custom_room_or_current_player(draft, missing):
    draft.phase = "InProgress"
    draft.data.update(isCustomGame=True, localPlayer=dict(summonerId=100, championId=10))
    if missing == "queue":
        draft.data["queue"] = {"id": 0}
    elif missing == "custom-flag":
        draft.data.pop("isCustomGame")
    elif missing == "local-identity":
        draft.data["localPlayer"].pop("summonerId")
    elif missing == "game-id":
        draft.data.pop("gameId")
    else:
        draft.data["localPlayer"].pop("championId")
    assert not draft.client.poll().match_seats


def test_known_same_custom_team_allows_missing_heroes_but_not_a_missing_player(draft):
    draft.selection["myTeam"] = roster(2)
    assert len(draft.client.poll().match_seats) == 2
    draft.phase = "InProgress"
    draft.data["teamTwo"] = [dict(summonerId=101), dict(summonerId=100)]
    assert [s.hero for s in draft.client.poll().match_seats] == ["11", "10"]
    draft.data["teamTwo"].pop(0)
    assert not draft.client.poll().match_seats


@pytest.mark.parametrize("phase", ["ChampSelect", "InProgress"])
@pytest.mark.parametrize("change", [dict(game_id="9999"), dict(custom_game=False), dict(queue_id=2400)])
def test_no_history_result_survives_context_change(draft, phase, change):
    c = draft.client
    state = c.poll()
    if phase == "InProgress":
        draft.phase = phase
        state = c.poll()

    def change_mid_read(*args, **kwargs):
        c._last = replace(state, **change)
        return {"games": {"games": [{"gameId": 1}]}}

    c._read = change_mid_read
    assert not list(c.draft_history(state.match_seats[0], lambda: True))
