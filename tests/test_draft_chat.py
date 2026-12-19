"""Fake League client from state polling through the one permitted team message."""
from contextlib import contextmanager
from dataclasses import replace
import re
from unittest.mock import Mock

import pytest
import requests

from haikesi import draft_chat as report
from haikesi import game
from haikesi.data import DataStore
from haikesi.draft_stats import Stats
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def store():
    root = resources() / "tencent"
    return DataStore(root, root, client=object())


def selection():
    return dict(localPlayerCellId=5, queueId=2400, chatDetails={"multiUserChatId": "draft-A"},
                myTeam=[dict(cellId=5+i, championId=h, summonerId=500+i, puuid=f"user-{i}",
                             nameVisibilityType="PUBLIC", gameName="must-not-appear")
                        for i, h in enumerate([516, 201, 51, 222, 119])])


def game_row(index, n):
    stats = dict(kills=3, assists=7, deaths=2+n, win=index % 5 <= n)
    return dict(gameId=1000+index, gameDuration=1200, queueId=2400, gameMode="KIWI",
                participantIdentities=[{"participantId": 1, "player": {
                    "summonerId": 500+n, "puuid": f"user-{n}"}}],
                participants=[dict(participantId=1, championId=51 if index % 2 else 164, stats=stats)])


class Fake:
    """All transport functions are test doubles. No process discovery or sockets."""
    def __init__(self, root, monkeypatch):
        self.client = game.GameClient()
        self.client._connection = game._Connection(10101, "fiction", None, root)
        self.lobby = selection()
        self.phase = "ChampSelect"
        self.game_id = 100
        self.chat = [dict(type="groupchat", id="party"), dict(type="chat", id="dm"),
                     dict(type="championSelect", id="draft-A@champ-select.pvp.net")]
        self.requests, self.posts = [], []
        self.on_read = lambda path: None
        self.on_post = lambda: None
        self.status = 201
        self.receipt = None
        self.readback_status = 200
        self.private = set()
        monkeypatch.setattr(self.client, "_discover", lambda: None)
        monkeypatch.setattr(self.client._session, "get", self.get)
        monkeypatch.setattr(self.client._session, "post", self.post)
        monkeypatch.setattr(game.requests, "Session", self.history_session)
        monkeypatch.setattr(report.time, "sleep", lambda _: None)
        self.initial = self.client.poll()

    @contextmanager
    def history_session(self):
        mock = Mock()
        mock.get = self.get
        yield mock
        assert not mock.trust_env

    def get(self, url, **kwargs):
        assert url.startswith("https://127.0.0.1:10101/") and not kwargs["allow_redirects"]
        path = url.split(":10101")[1]
        self.requests.append(path)
        self.on_read(path)
        if path == "/lol-gameflow/v1/gameflow-phase":
            data = self.phase
        elif path == "/lol-gameflow/v1/session":
            data = {"gameData": dict(gameId=self.game_id,
                                      queue={"id": self.lobby.get("queueId")} if self.lobby.get("queueId") is not None else {},
                                      queueId=self.lobby.get("queueId"))}
        elif path == "/lol-champ-select/v1/session":
            data = self.lobby
        elif path == "/lol-chat/v1/conversations":
            data = self.chat
        elif self.receipt and path == f"{game._CHATS}/{self.chat[-1]['id']}/messages/test-message":
            return Mock(status_code=self.readback_status, content=b"{}", json=Mock(return_value=self.receipt))
        elif path.startswith("/lol-summoner/v1/summoners/"):
            sid = int(path.split("/")[-1])
            data = dict(summonerId=sid, puuid=f"user-{sid-500}")
        else:
            match = re.fullmatch(r"/lol-match-history/v1/products/lol/user-(\d)/matches"
                                 r"\?begIndex=(\d+)&endIndex=(\d+)", path)
            assert match, path
            n, start, end = map(int, match.groups())
            if n in self.private:
                return Mock(status_code=403, content=b"")
            data = {"games": {"games": [game_row(i, n) for i in range(start, end+1)]}}
        return Mock(status_code=200, content=b"{}", json=Mock(return_value=data))

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        self.on_post()
        self.receipt = dict(id="test-message", type="chat", body=kwargs["json"]["body"],
                            fromPuuid="user-0", fromSummonerId=500, isHistorical=False)
        return Mock(status_code=self.status, content=b"{}", json=Mock(return_value=self.receipt))

    def send(self, store, *, active=lambda: True, limit=50):
        return report.send_report(self.initial, store, limit, active, client_factory=lambda path: self.client)


@pytest.fixture()
def scenario(tmp_path, monkeypatch):
    return Fake(tmp_path, monkeypatch)


@pytest.mark.parametrize("limit,pages", [(20, 1), (50, 3), (100, 5)])
def test_one_user_request_one_team_post(scenario, store, limit, pages):
    f = scenario
    assert "user-0" not in repr(f.initial) and "draft-A" not in repr(f.initial)
    assert f.posts == [] and not any("history" in p for p in f.requests)
    result = f.send(store, limit=limit)
    assert len(f.posts) == 1
    url, options = f.posts[0]
    assert url == "https://127.0.0.1:10101/lol-chat/v1/conversations/draft-A@champ-select.pvp.net/messages"
    assert options["allow_redirects"] is False and options["json"] == {"type": "chat", "body": result.text}
    assert result.receipt == "retained" and not result.uncertain
    assert sum("/messages/" in p for p in f.requests) == 1
    assert not any(p.endswith("/messages") for p in f.requests)
    assert result.roster == f.initial.draft_seats
    assert len(result.text) <= game.DRAFT_CHAT_LIMIT
    assert result.text.split("\n") == [
        "1楼 🐂 纯牛马 | 海斗胜率20% | KDA 5.0",
        "2楼 🐴 下等马 | 海斗胜率40% | KDA 3.3",
        "3楼 🐎 中等马 | 海斗胜率60% | KDA 2.5",
        "4楼 🏇 上等马 | 海斗胜率80% | KDA 2.0",
        "5楼 🦄 千里马 | 海斗胜率100% | KDA 1.7",
    ]
    lines = result.detail.splitlines()
    assert len(lines) == 8 and f"最多{limit}场" in lines[0] and "胜率与KDA" in lines[0]
    assert [s[:2] for s in lines[1:6]] == ["1楼", "2楼", "3楼", "4楼", "5楼"]
    assert all(label in row for label, row in zip(
        ("🐂 纯牛马", "🐴 下等马", "🐎 中等马", "🏇 上等马", "🦄 千里马"), lines[1:6]))
    assert f"{limit}场 胜率60.0% KDA2.50" in lines[3]
    assert f"凯特琳 个人{limit*3//10}胜/{limit//2}场 | 腾讯101胜率49.95%" in lines[3]
    assert lines[-2:] == ["阵容分析：前排充足，物理输出偏多", "搭配建议：可考虑补充持续魔法伤害"]
    assert not any(s in result.text + result.detail for s in ("user-", "must-not-appear", "fiction", "draft-A"))
    assert result.text not in repr(result) and result.detail not in repr(result)
    assert sum("/matches?" in p for p in f.requests) == 5*pages


def test_swapped_players_go_to_latest_floor_with_their_actual_champion(scenario, store):
    f = scenario
    def on_read(path):
        if path == "/lol-gameflow/v1/session" and f.requests.count(path) == 3:
            f.lobby["myTeam"].reverse()
            f.lobby["myTeam"][0]["championId"] = 164
    f.on_read = on_read
    result = f.send(store)
    assert len(f.posts) == 1
    assert result.text.startswith("1楼 🦄 千里马 | 海斗胜率100%")
    assert result.text.split("\n")[-1].startswith("5楼 🐂 纯牛马 | 海斗胜率20%")
    assert "1楼 🦄 千里马 50场 胜率100.0% KDA1.67 | 卡蜜尔 个人25胜/25场" in result.detail
    assert "5楼 🐂 纯牛马" in result.detail
    assert result.roster[0].hero == "164" and result.roster[0].puuid == "user-4"


def test_private_missing_and_unpicked_are_not_guessed(scenario, store):
    f = scenario
    team = f.lobby["myTeam"]
    team[2].update(nameVisibilityType="HIDDEN", obfuscatedPuuid="hidden")
    team[3].pop("puuid")
    team[4]["championId"] = 0
    f.initial = f.client.poll()
    f.private = {1}
    result = f.send(store)
    assert len(f.posts) == 1
    assert result.text.count("战绩暂缺") == 2
    assert result.text.split("\n")[1:3] == ["2楼 战绩暂缺", "3楼 战绩暂缺"]
    assert result.detail.count("战绩暂缺") == 2
    assert "3楼 战绩暂缺 | 凯特琳 个人— | 腾讯101胜率49.95%" in result.detail
    assert all("user-2" not in p and "/502" not in p for p in f.requests)
    assert "/lol-summoner/v1/summoners/503" in f.requests
    assert "5楼 🦄 千里马" in result.text and "待选英雄" in result.detail
    assert "阵容尚未确定" in result.detail
    assert "纯牛马" not in result.text + result.detail


@pytest.mark.parametrize("case", ["cancel","room","phase","team","queue","game","late_swap","room_change",
                                  "double","dm","unsafe","disconnected","inactive","manual","missing"])
def test_no_post_outside_matched_selection(scenario, store, case):
    f = scenario
    if case == "room":
        f.chat[-1]["id"] = "other"
    elif case == "phase":
        f.phase = "InProgress"
    elif case == "team":
        f.lobby["myTeam"][0]["puuid"] = "another-player"
    elif case == "queue":
        f.lobby["queueId"] = 450
    elif case == "game":
        f.game_id = 111
    elif case == "double":
        f.chat.append(f.chat[-1])
    elif case == "dm":
        f.chat = f.chat[:-1]
    elif case == "unsafe":
        f.chat[-1].update(id="../other", jid="draft-A")
    elif case == "inactive":
        f.initial = replace(f.initial, phase="Lobby")
    elif case == "disconnected":
        f.initial = replace(f.initial, connected=False)
    elif case == "manual":
        f.initial = replace(f.initial, queue_id=450)
    elif case == "missing":
        f.lobby["myTeam"].pop()
    elif case in ("late_swap", "room_change"):
        def read(path):
            if path == "/lol-chat/v1/conversations" and f.requests.count(path) == 2:
                if case == "late_swap":
                    f.lobby["myTeam"][0]["championId"] = 164
                else:
                    f.chat[-1]["id"] = "draft-B"
        f.on_read = read
    result = f.send(store, active=lambda: case != "cancel")
    assert not result.text and not f.posts


def test_wait_for_room_but_never_retry_post(scenario, store):
    f = scenario
    chat = f.chat.pop()
    def read(path):
        if path == "/lol-chat/v1/conversations" and f.requests.count(path) == 3:
            f.chat.append(chat)
    f.on_read = read
    f.on_post = Mock(side_effect=requests.Timeout("private data"))
    result = f.send(store)
    assert len(f.posts) == 1 and "不会自动重发" in result.status and "private data" not in repr(result)


@pytest.mark.parametrize("status", [301, 400, 403, 429, 500])
def test_post_failure_is_not_success(scenario, store, status):
    scenario.status = status
    result = scenario.send(store)
    assert len(scenario.posts) == 1 and not result.text


def test_no_personal_stats_never_claims_a_loss(scenario, store):
    scenario.private = set(range(5))
    result = scenario.send(store)
    for text in (result.text, result.detail):
        assert text.count("战绩暂缺") == 5 and "纯牛马" not in text
    assert result.text == "\n".join(f"{n}楼 战绩暂缺" for n in range(1, 6))
    assert "101胜率" in result.detail and "阵容分析" in result.detail


def test_single_record_in_team_is_not_ranked(scenario, store):
    scenario.private = {0, 1, 3, 4}
    result = scenario.send(store)
    assert result.receipt == "retained" and len(scenario.posts) == 1
    assert result.text.split("\n") == [
        "1楼 战绩暂缺", "2楼 战绩暂缺",
        "3楼 未分档 | 海斗胜率60% | KDA 2.5",
        "4楼 战绩暂缺", "5楼 战绩暂缺",
    ]


@pytest.mark.parametrize("score", ["1946", "暂无"])
def test_client_rejects_legacy_score_suffix_before_post(scenario, score):
    titles = ("🦄 千里马", "🏇 上等马", "🐎 中等马", "🐴 下等马", "🐂 纯牛马")
    legacy = "\n".join(f"{i}楼 {title} | 海斗胜率40% | KDA 3.4 | 海斗综合分{score}"
                       for i, title in enumerate(titles, 1))
    assert len(legacy) <= game.DRAFT_CHAT_LIMIT
    room = scenario.client.draft_conversation()
    assert room
    with pytest.raises(game.DraftChanged):
        scenario.client.post_draft_report(room, legacy, lambda: True)
    assert not scenario.posts


def test_oversized_report_is_never_truncated_or_split(scenario, store, monkeypatch):
    monkeypatch.setattr(report, "format_lines", lambda rows, limit: "长" * (game.DRAFT_CHAT_LIMIT + 1))
    with pytest.raises(ValueError, match="过长"):
        scenario.send(store)
    assert not scenario.posts


@pytest.mark.parametrize("separator,receipt", [("\r\n", "retained"), (" ", "unconfirmed")])
def test_client_line_endings_affect_verification_but_never_cause_replay(scenario, store, separator, receipt):
    def on_read(path):
        if path.endswith("/messages/test-message"):
            body = scenario.receipt["body"]
            scenario.receipt["body"] = body.replace("\n", separator)
    scenario.on_read = on_read
    result = scenario.send(store)
    assert len(scenario.posts) == 1
    assert scenario.posts[0][1]["json"]["body"] == result.text
    assert result.text.count("\n") == 4 and "\r" not in result.text
    assert result.receipt == receipt and result.uncertain == (receipt != "retained")
    assert ("已核对" in result.status) == (receipt == "retained")


@pytest.mark.parametrize("status,receipt", [(404, "missing"), (410, "missing"), (500, "unconfirmed")])
def test_post_accepted_then_single_message_not_confirmed(scenario, store, status, receipt):
    scenario.readback_status = status
    result = scenario.send(store)
    assert result.uncertain and result.receipt == receipt
    assert len(scenario.posts) == 1 and sum("/messages/" in p for p in scenario.requests) == 1
    assert scenario.posts[0][1]["json"]["body"] == result.text
    assert "3楼 🐎 中等马" in result.text and "腾讯101胜率49.95%" in result.detail
    assert "已核对" not in result.status


def test_alternate_room_and_game_identifier_fields(scenario, store):
    f = scenario
    f.game_id = 0
    f.lobby["gameId"] = 18888777733334
    f.lobby["chatDetails"] = {"chatRoomName": "draft-A"}
    f.chat[-1] = dict(type="championSelect", id="opaque-id", pid="draft-A@champ-select.pvp.net")
    f.initial = f.client.poll()
    assert f.initial.game_id == str(f.lobby["gameId"])
    assert f.send(store).text
    assert f.posts[0][0].endswith("/opaque-id/messages")


@pytest.mark.parametrize("case", ["ambiguous","conflict","final_room","final_id","final_phase"])
def test_cancel_on_missing_or_changed_match_binding(scenario, store, case):
    f = scenario
    if case == "ambiguous":
        f.game_id = 0
        f.lobby.pop("chatDetails")
        f.initial = f.client.poll()
    elif case == "conflict":
        f.lobby["gameId"] = 23
    else:
        def on_read(path):
            if path == "/lol-chat/v1/conversations" and f.requests.count(path) == 2:
                if case == "final_room":
                    f.lobby["chatDetails"]["multiUserChatId"] = "draft-B"
                elif case == "final_id":
                    f.lobby["gameId"] = 789
                else:
                    f.phase = "GameStart"
        f.on_read = on_read
    assert not f.send(store).text and not f.posts


@pytest.mark.parametrize("details", [None, {}, {"multiUserChatId": " "}, {"chatRoomName": "../bad"}])
def test_game_id_alone_never_authorizes_a_leftover_room(scenario, store, details):
    f = scenario
    f.lobby["chatDetails"] = details
    f.chat[-1]["id"] = "previous-room"
    f.initial = f.client.poll()
    assert f.initial.game_id == "100" and not report.ready(f.initial)
    assert f.client.draft_conversation() is None
    assert not f.send(store).text and not f.posts
    assert not any("/matches?" in p for p in f.requests)


def test_invalid_identity_never_enters_path(scenario, store):
    f = scenario
    team = f.lobby["myTeam"]
    for r, value in zip(team, ["current-summoner", "../abc", "x?query", "0", "x/foo"]):
        r.update(puuid=value, summonerId=0)
    f.initial = f.client.poll()
    assert f.send(store).text.count("战绩暂缺") == 5
    assert not any("/matches?" in p for p in f.requests)


def test_valid_display_names_all_heroes(scenario, store):
    seats = list(scenario.initial.draft_seats)
    rows = [Stats(20, 8, 3.4, 1946)] * 5
    for hid in store.heroes():
        seats[0] = replace(seats[0], hero=hid)
        state = replace(scenario.initial, draft_seats=tuple(seats))
        text = report.format_report(state, rows, store, 20)
        assert "未知英雄" not in text and "海斗分" in text and len(text) < 600
        compact = report.chat_line(state, rows, store, 20)
        assert store.heroes()[hid]["name"] not in compact and len(compact) <= game.DRAFT_CHAT_LIMIT
        assert len(compact.split("\n")) == 5
        assert all(line.endswith("海斗胜率40% | KDA 3.4") for line in compact.split("\n"))
        assert all(title in compact for title in ("千里马", "上等马", "中等马", "下等马", "纯牛马"))


@pytest.mark.parametrize("row", [
    {"cellId": True}, {"cellId": 6}, {"summonerId": 501}, {"puuid": "user-1"}])
def test_ambiguous_players_do_not_bind(row):
    lobby = selection()
    lobby["myTeam"][0].update(row)
    assert not game._draft_seats(lobby)
