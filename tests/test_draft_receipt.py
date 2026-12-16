"""Only synthetic receipts. No real room, account, keyboard, client discovery or sockets."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
import requests

from haikesi import game


ROOM = "draft-fixture@champ.example"
BODY = "1楼 战绩暂缺\n2楼 战绩暂缺"
MID = "msg-1:abc.xyz"
URL = f"https://127.0.0.1:10101/lol-chat/v1/conversations/{ROOM}/messages"


@pytest.fixture
def draft(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected requests transport or client discovery")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(game.requests, "Session", MagicMock)
    monkeypatch.setattr(game.GameClient, "_discover", forbidden)
    client = game.GameClient()
    client._connection = game._Connection(10101, "fixture", None, tmp_path)
    selection = dict(queueId=3270, gameId=43, isCustomGame=True, localPlayerCellId=6,
                     chatDetails=dict(multiUserChatId="draft-fixture"),
                     myTeam=[dict(cellId=5, puuid="dummy-partner", summonerId=111, championId=164),
                             dict(cellId=6, puuid="dummy-self", summonerId=222, championId=51)])
    receipt = dict(id=MID, type="chat", body=BODY, fromPuuid="dummy-self",
                   fromSummonerId=222, isHistorical=False)
    f = SimpleNamespace(selection=selection, active=True, receipt=receipt, message=receipt.copy(),
                        phase="ChampSelect", game_data=dict(gameId=43, queueId=3270),
                        client=client, transport=client._session, elapsed=0.0,
                        after_delay=lambda: None, after_read=lambda: None)

    def get(route):
        return {"/lol-gameflow/v1/gameflow-phase": f.phase,
                "/lol-gameflow/v1/session": {"gameData": f.game_data},
                "/lol-champ-select/v1/session": f.selection}[route]

    def read(route):
        if route != game._CHATS:
            pytest.fail("Unexpected list or other chat request")
        return [dict(id="party", type="groupchat"), dict(type="championSelect", id=ROOM)]

    client._get = get
    client._read = Mock(side_effect=read)
    assert client.poll().draft_seats[1].cell == 6
    f.post = Mock(status_code=200, content=b"{}", json=Mock(side_effect=lambda: f.receipt))
    f.reply = Mock(status_code=200, content=b"{}", json=Mock(side_effect=lambda: f.message))
    f.transport.post.return_value = f.post

    def delay(seconds):
        assert f.transport.post.called and not f.transport.get.called
        f.elapsed += seconds
        f.after_delay()

    def read_one(url, **kwargs):
        if url != URL + "/" + MID or kwargs.get("allow_redirects") is not False:
            pytest.fail("Only the submitted room/message ID may be queried")
        if not 0.25 <= f.elapsed <= 2.0:
            pytest.fail("Missing or excessive retention delay")
        f.after_read()
        return f.reply

    monkeypatch.setattr(game.time, "sleep", delay)
    f.transport.get.side_effect = read_one
    f.submit = lambda: client.post_draft_report(ROOM, BODY, lambda: f.active)
    yield f
    f.transport.post.assert_called_once()
    assert f.transport.post.call_args.args == (URL,)
    assert f.transport.post.call_args.kwargs["json"] == dict(body=BODY, type="chat")
    assert f.transport.get.call_count <= 1
    client._read.assert_called_once_with(game._CHATS)
    client.close()


@pytest.mark.parametrize("change", [{}, {"fromPuuid": ""}, {"fromSummonerId": 0},
                                    {"fromSummonerId": "222", "conversationId": ROOM}])
@pytest.mark.parametrize("status", [200, 201])
def test_only_verified_local_message_still_present_counts_as_retained(draft, status, change):
    draft.post.status_code = status
    draft.receipt.update(change)
    draft.message.update(change)
    assert draft.submit() == "retained"
    draft.transport.get.assert_called_once()
    draft.post.close.assert_called_once()
    draft.reply.close.assert_called_once()


@pytest.mark.parametrize("source", ["receipt", "message"])
def test_crlf_is_equivalent_on_readback_only(draft, source):
    getattr(draft, source)["body"] = BODY.replace("\n", "\r\n")
    assert draft.submit() == "retained"
    draft.transport.get.assert_called_once()


@pytest.mark.parametrize("source", ["receipt", "message"])
@pytest.mark.parametrize("body", [
    BODY.replace("\n", space) for space in ("", " ", r"\n", "\r", "\n\n", "\u2028")
] + [BODY[:-1], BODY.split("\n")[0], BODY.replace("2楼", "3楼"), BODY + "\n", None, [BODY]])
def test_merged_or_edited_lines_do_not_confirm_a_send(draft, source, body):
    getattr(draft, source)["body"] = body
    assert draft.submit() == "unconfirmed"
    assert draft.transport.get.call_count == int(source == "message")


@pytest.mark.parametrize("source", ["receipt", "message"])
@pytest.mark.parametrize("change", [
    {"fromPuuid": "dummy-partner"}, {"fromSummonerId": 111},
    {"fromPuuid": "", "fromSummonerId": 0}, {"fromPuuid": "dummy-partner", "fromSummonerId": 111},
    {"isHistorical": True}, {"type": "system"}, {"body": BODY + " "}, {"conversationId": "other"},
])
def test_no_confirmation_from_matching_text_alone(draft, source, change):
    getattr(draft, source).update(change)
    assert draft.submit() == "unconfirmed"
    assert draft.transport.get.call_count == int(source == "message")


@pytest.mark.parametrize("invalid", ["", None, 123, "null", "0", ".", "..", "../other", "x/y",
                                     "x%2Fy", "id?query=1", "x#test", "id\n", "x"*129])
def test_invalid_receipt_message_identifier_is_never_queried(draft, invalid):
    draft.receipt["id"] = invalid
    assert draft.submit() == "unconfirmed"
    draft.transport.get.assert_not_called()


@pytest.mark.parametrize("change", ["empty", "oversized", "bad-json", "wrong-shape", "synthetic-game"])
def test_unusable_post_receipt_is_not_a_send_failure(draft, change):
    if change == "empty":
        draft.post.status_code = 204
    elif change == "oversized":
        draft.post.content = b"x" * 33000
    elif change == "bad-json":
        draft.post.json.side_effect = ValueError("private diagnostic")
    elif change == "wrong-shape":
        draft.receipt = [draft.receipt]
    else:
        draft.selection.pop("gameId")
        draft.client._last = replace(draft.client._last, game_id="local-4")
    assert draft.submit() == "unconfirmed"
    draft.transport.get.assert_not_called()


@pytest.mark.parametrize("status,expected", [(404, "missing"), (410, "missing"), (403, "unconfirmed"),
                                            (204, "unconfirmed"), (302, "unconfirmed"), (500, "unconfirmed")])
def test_single_message_read_status_is_not_a_post_failure(draft, status, expected):
    draft.reply.status_code = status
    assert draft.submit() == expected
    draft.transport.get.assert_called_once()
    draft.reply.close.assert_called_once()


@pytest.mark.parametrize("field", ["isDeleted", "isRetracted"])
def test_explicit_withdrawal_of_same_message_only(draft, field):
    draft.message.update({field: True, "body": ""})
    assert draft.submit() == "missing"


@pytest.mark.parametrize("cause", ["wrong-id", "timeout", "malformed", "offline", "unexpected"])
def test_read_errors_after_write_are_uncertain_and_no_retry(draft, cause):
    if cause == "wrong-id":
        draft.message.update(id="other", isDeleted=True)
    elif cause == "timeout":
        draft.transport.get.side_effect = requests.Timeout("private diagnostic")
    elif cause == "malformed":
        draft.reply.json.side_effect = ValueError("invalid payload")
    elif cause == "offline":
        draft.reply.json.side_effect = game._LCUError("late disconnect")
    else:
        draft.reply.json.side_effect = RuntimeError("unexpected")
    assert draft.submit() == "unconfirmed"
    draft.transport.get.assert_called_once()


@pytest.mark.parametrize("when", ["after_delay", "after_read"])
@pytest.mark.parametrize("change", ["phase", "room", "match", "owner", "seats", "cancelled", "connection",
                                    "other-session", "queue-change"])
def test_room_or_phase_transition_cannot_be_classified_as_missing(draft, when, change):
    draft.reply.status_code = 404

    def invalidate():
        if change == "phase":
            draft.phase = "GameStart"
        elif change == "room":
            draft.selection["chatDetails"]["multiUserChatId"] = "different"
        elif change == "match":
            draft.selection["gameId"] = 44
        elif change == "owner":
            draft.selection["localPlayerCellId"] = 5
        elif change == "seats":
            draft.selection["myTeam"][0]["puuid"] = "replacement"
        elif change == "cancelled":
            draft.active = False
        elif change == "connection":
            draft.client._connection = None
        elif change == "other-session":
            draft.game_data["gameId"] = 44
        elif change == "queue-change":
            draft.game_data["queue"] = {"id": 450}

    setattr(draft, when, invalidate)
    assert draft.submit() == "unconfirmed"
    assert draft.transport.get.call_count == int(when == "after_read")


@pytest.mark.parametrize("source", ["selection", "game_data"])
def test_one_source_can_supply_the_match_id_if_the_other_omits_it(draft, source):
    getattr(draft, source).pop("gameId")
    assert draft.submit() == "retained"
    draft.transport.get.assert_called_once()


@pytest.mark.parametrize("status,error", [(404, game._LCUError), (403, game._LCUError),
                                         (500, game.DraftUncertain), ("timeout", game.DraftUncertain)])
def test_post_rejection_and_ambiguous_request_keep_original_exception_rules(draft, status, error):
    if status == "timeout":
        draft.transport.post.side_effect = requests.Timeout("private diagnostic")
    else:
        draft.post.status_code = status
    with pytest.raises(error) as outcome:
        draft.submit()
    assert type(outcome.value) is error
    draft.transport.get.assert_not_called()
