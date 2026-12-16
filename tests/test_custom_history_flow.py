"""Synthetic custom room through both report paths, with only in-memory transports."""
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from haikesi import draft_chat, game, live, match_chat
from haikesi.data import DataStore
from haikesi.runtime import resources


def history_game(number, queue, *, hero=51, win=True, kda=(80, 1, 20), **metadata):
    kills, deaths, assists = kda
    return dict(gameId=number, queueId=queue, gameMode="KIWI", gameDuration=1200,
                participants=[dict(puuid="fixture-self", summonerId=100, championId=hero,
                                   stats=dict(kills=kills, deaths=deaths, assists=assists, win=win))],
                **metadata)


def other_games():
    # The custom entries carrying 2400 must be excluded even when the queue matches.
    return [history_game(1, 3270, isCustomGame=True), history_game(2, 3270),
            history_game(3, 450), history_game(4, 2410), history_game(5, 420),
            history_game(6, 2400, isCustomGame=True), history_game(7, 2400, gameType="custom"),
            history_game(8, 2400, gameType="CUSTOM_GAME")]


@pytest.fixture
def flow(monkeypatch, tmp_path):
    """Leave GameClient's parsing, paging, final checks and HTTP result handling intact."""
    store = DataStore(resources() / "tencent", tmp_path / "data", client=object())
    state = SimpleNamespace(phase="ChampSelect", history=other_games(), starts=[], history_status=200)
    selection = dict(gameId=123456, queueId=3270, isCustomGame=True, benchEnabled=True,
                     localPlayerCellId=5, chatDetails={"multiUserChatId": "test-draft"},
                     myTeam=[dict(cellId=5, championId=51, puuid="fixture-self",
                                  summonerId=100, nameVisibilityType="VISIBLE")])
    state.selection = selection

    def read(url, **kwargs):
        route = urlsplit(url)
        assert route.netloc == "127.0.0.1:10101" and not kwargs["allow_redirects"]
        status = 200
        if route.path == "/lol-gameflow/v1/gameflow-phase":
            data = state.phase
        elif route.path == "/lol-gameflow/v1/session":
            data = {"gameData": {"gameId": 123456, "queueId": 0}}
        elif route.path == "/lol-champ-select/v1/session":
            assert state.phase == "ChampSelect"
            data = selection
        elif route.path == game._CHATS:
            assert state.phase == "ChampSelect"
            data = [dict(type="chat", id="private"), dict(type="groupchat", id="unrelated"),
                    dict(type="championSelect", id="test-draft@champ.example")]
        else:
            assert route.path == "/lol-match-history/v1/products/lol/fixture-self/matches"
            start = int(parse_qs(route.query)["begIndex"][0])
            state.starts.append((state.phase, start))
            status = state.history_status
            data = {"games": {"games": state.history[start:start+20]}}
        return Mock(status_code=status, content=b"{}", json=Mock(return_value=data))

    def forbidden(*args, **kwargs):
        pytest.fail("Live game access and keyboard submission are forbidden")

    state.post = Mock(return_value=Mock(status_code=201, content=b"", json=Mock(return_value=None)))

    def session():
        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.get.side_effect = read
        fake.post = state.post
        return fake

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(game.requests, "Session", session)
    monkeypatch.setattr(game.GameClient, "_discover",
                        lambda self: game._Connection(10101, "fixture", None, tmp_path))
    monkeypatch.setattr(match_chat, "submit", forbidden)
    state.snapshot = Mock(return_value={
        "activePlayer": {"riotId": "fixture#1"},
        "allPlayers": [dict(riotId="fixture#1", championId=51, team="ORDER"),
                       dict(riotId="fixture#2", championId=164, team="CHAOS")],
    })
    monkeypatch.setattr(live, "_snapshot", state.snapshot)
    client = game.GameClient()
    initial = client.poll()
    assert initial.custom_game and initial.queue_id == 3270 and draft_chat.ready(initial)

    def draft(limit=50):
        return draft_chat.send_report(client.poll(), store, limit, lambda: True)

    def prepare(limit=50):
        state.phase = "InProgress"
        playing = client.poll()
        assert playing.custom_game and playing.queue_id == 3270 and match_chat.ready(playing)
        return match_chat.prepare(playing, store, limit, client, lambda: True)

    state.draft, state.prepare = draft, prepare
    yield state
    client.close()


@pytest.mark.parametrize("limit", [20, 50, 100])
def test_official_matching_only_across_pages_in_both_phases(flow, limit):
    flow.history.extend(history_game(i, 450) for i in range(9, 20))
    flow.history.extend([
        history_game(20, 2400, gameType="MATCHED_GAME", kda=(2, 1, 4)),
        history_game(21, "2400", hero=164, win=False, kda=(3, 2, 3)),
    ])
    report = flow.draft(limit)
    assert report.uncertain and report.receipt == "unconfirmed"
    assert report.text == "1楼 单人不分档 | 海斗胜率50% | KDA 4.0"
    assert "2场 胜率50.0% KDA4.00" in report.detail and "单人不分档" in report.detail
    assert "凯特琳 个人1胜/1场" in report.detail and "腾讯101胜率49.95%" in report.detail
    assert "2楼" not in report.text + report.detail and "阵容分析" not in report.text + report.detail
    brief = flow.prepare(limit)
    assert brief.text == "凯特琳 单人不分档 | 海斗胜率50% | KDA 4.0"
    assert "千里马" not in report.text + report.detail and "fixture" not in report.text + report.detail + brief.text
    assert flow.starts == [("ChampSelect", 0), ("ChampSelect", 20), ("InProgress", 0), ("InProgress", 20)]
    flow.post.assert_called_once()
    assert flow.post.call_args.args[0].endswith("/test-draft@champ.example/messages")
    assert flow.post.call_args.kwargs["json"] == {"type": "chat", "body": report.text}
    assert flow.snapshot.call_count == 2


def test_scored_history_keeps_score_private_in_both_phases(flow):
    match = history_game(21, 2400, kda=(2, 1, 4))
    player = match["participants"][0]
    player["teamId"] = 100
    # Equal contributions in a full lobby give the winner a known score of 2575.
    match["participants"].extend(
        dict(teamId=100 if i < 5 else 200, stats=dict(player["stats"], win=i < 5))
        for i in range(1, 10))
    flow.history.append(match)
    draft = flow.draft()
    assert draft.text == "1楼 单人不分档 | 海斗胜率100% | KDA 6.0"
    assert flow.post.call_args.kwargs["json"]["body"] == draft.text
    assert "1楼 1场 胜率100.0% KDA6.00 | 凯特琳 个人1胜/1场" in draft.detail
    assert flow.prepare().text == "凯特琳 单人不分档 | 海斗胜率100% | KDA 6.0"


@pytest.mark.parametrize("source", ["other-queues", "empty", "private"])
def test_unknown_history_is_not_a_loss_or_rank_in_either_phase(flow, source):
    if source == "empty":
        flow.history.clear()
    elif source == "private":
        flow.history_status = 403
        flow.history.append(history_game(100, 2400))
    report = flow.draft()
    assert report.text == "1楼 单人不分档 | 战绩暂缺"
    assert "1楼 战绩暂缺" in report.detail and "凯特琳 个人—" in report.detail
    assert "KDA" not in report.text + report.detail and "腾讯101胜率" in report.detail
    brief = flow.prepare()
    assert brief.text == "凯特琳 单人不分档 | 战绩暂缺"
    assert not any(word in report.text + report.detail + brief.text
                   for word in ("千里马", "上等马", "中等马", "下等马", "纯牛马", "个人0场"))
    flow.post.assert_called_once()


@pytest.mark.parametrize("code", [200, 201, 204, 400, 401, 403, 404, 405, 409, 413, 422, 429,
                                  301, 408, 500, 503, "timeout", "disconnect"])
def test_draft_post_success_rejection_and_unknown_delivery_are_distinct(flow, code):
    if code in ("timeout", "disconnect"):
        error = requests.Timeout if code == "timeout" else requests.ConnectionError
        flow.post.side_effect = error("private transport detail")
    else:
        flow.post.return_value.status_code = code
    report = flow.draft()
    flow.post.assert_called_once()
    if code in (200, 201, 204):
        assert report.text and report.uncertain and report.receipt == "unconfirmed"
        assert report.text == flow.post.call_args.kwargs["json"]["body"]
        assert "单人不分档" in report.text and "1楼 战绩暂缺" in report.detail
    elif code in (400, 401, 403, 404, 405, 409, 413, 422, 429):
        assert not report.text and not report.uncertain and "未发送" in report.status
        assert report.receipt == "rejected"
    else:
        assert not report.text and report.uncertain and "不会自动重发" in report.status
        assert report.receipt == "uncertain"
    assert "private transport detail" not in repr(report)


@pytest.mark.parametrize("hero,name,rate", [(85, "凯南", "44.92%"), (164, "卡蜜尔", "47.92%"),
                                           (115, "吉格斯", "49.74%"), (51, "凯特琳", "49.95%")])
def test_solo_repeated_press_uses_new_selection_and_relevant_history(flow, hero, name, rate):
    flow.history.extend([history_game(20, 2400, hero=hero, kda=(2, 1, 4)),
                         history_game(21, 2400, hero=201, win=False, kda=(3, 2, 3))])
    slot = flow.selection["myTeam"][0]
    slot["championId"] = 0
    before = flow.draft()
    assert before.text == "1楼 单人不分档 | 海斗胜率50% | KDA 4.0"
    assert "1楼 2场 胜率50.0% KDA4.00 | 待选英雄" in before.detail
    assert not before.roster[0].hero
    slot["championId"] = hero
    flow.post.assert_called_once()
    after = flow.draft()
    assert after.text == before.text
    assert f"{name} 个人1胜/1场 | 腾讯101胜率{rate}" in after.detail
    assert after.roster[0].hero == str(hero) and not before.roster[0].hero
    assert "待选英雄" not in after.detail + after.text and name not in before.detail + before.text
    assert [call.kwargs["json"] for call in flow.post.call_args_list] == [
        {"type": "chat", "body": before.text}, {"type": "chat", "body": after.text}]
    for result in (before, after):
        assert result.uncertain and len(result.text.splitlines()) == 1
        assert len(result.detail.splitlines()) == 2 and "单人不分档" in result.detail
        assert not any(word in result.text + result.detail for word in ("fixture", "千里马", "纯牛马"))


@pytest.mark.parametrize("second", [None, {"activePlayer": {}, "allPlayers": []}])
def test_missing_live_snapshot_is_not_a_verified_solo_team(flow, second):
    flow.snapshot.side_effect = [flow.snapshot.return_value, second]
    brief = flow.prepare()
    assert not brief.text and brief.status == match_chat.STALE
    assert flow.starts == [("InProgress", 0)]
    flow.post.assert_not_called()
