"""Synthetic selection and room variants. Never discover a client or touch a socket."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from haikesi import draft_chat, game

BODY = "\n".join(f"{n}楼 战绩暂缺" for n in range(1, 6))


@pytest.fixture
def draft(monkeypatch, tmp_path):
    monkeypatch.setattr(game.requests, "Session", MagicMock)
    client = game.GameClient()
    client._connection = game._Connection(12345, "dummy", None, tmp_path)
    client._discover = MagicMock(side_effect=AssertionError("unexpected discovery"))
    client._session.post.return_value.status_code = 201
    data = dict(gameId=17, queue={"id": 2400})
    selection = dict(gameId=17, queueId="2400", localPlayerCellId=0,
                     chatDetails={"multiUserChatId": "draft-A@champ.example"},
                     myTeam=[dict(cellId=i, championId=i+1, puuid=f"fake-{i}") for i in range(5)])
    room = dict(type="championSelect", id="draft-A@champ.example")
    conversations = [dict(type="groupchat", id="party"), room]
    client._get = {
        "/lol-gameflow/v1/gameflow-phase": "ChampSelect",
        "/lol-gameflow/v1/session": {"gameData": data},
        "/lol-champ-select/v1/session": selection,
    }.__getitem__
    client._read = {game._CHATS: conversations}.__getitem__
    yield SimpleNamespace(client=client, selection=selection, data=data, room=room,
                          conversations=conversations)
    client._session.get.assert_not_called()
    client.close()


@pytest.mark.parametrize("primary", [None, "", " \t", "0", "null", "undefined"])
def test_room_name_when_primary_is_a_placeholder(draft, primary):
    draft.selection["chatDetails"] = dict(multiUserChatId=primary, chatRoomName=" draft-A ")
    assert draft_chat.ready(draft.client.poll())
    assert draft.client.draft_conversation() == "draft-A@champ.example"


@pytest.mark.parametrize("field", ["id", "jid", "pid"])
def test_bound_short_encoded_and_qualified_room_identifiers(draft, field):
    draft.selection["chatDetails"] = dict(multiUserChatId="draft-A%40CHAMP.EXAMPLE")
    draft.room["id"] = "opaque"
    draft.room[field] = "draft-A%40champ.example"
    client = draft.client
    assert client.poll().draft_room == "draft-A@champ.example"
    expected = "draft-A@champ.example" if field == "id" else "opaque"
    assert client.draft_conversation() == expected
    draft.selection["chatDetails"] = dict(chatRoomName="draft-A@champ.example")
    client.post_draft_report(expected, BODY, lambda: True)
    client._session.post.assert_called_once()
    assert client._session.post.call_args.args[0].endswith(f"/{expected}/messages")


@pytest.mark.parametrize("placeholder", [None, "", 0, "0"])
def test_queue_placeholder_requires_an_independent_confirmed_queue(draft, placeholder):
    draft.selection["queueId"] = draft.data["queueId"] = placeholder
    client = draft.client
    state = client.poll()
    assert draft_chat.ready(state) and len(state.match_seats) == 5
    client.post_draft_report(client.draft_conversation(), BODY, lambda: True)
    client._session.post.assert_called_once()
    draft.data.pop("queue")
    unknown = client.poll()
    assert not draft_chat.ready(unknown) and not unknown.match_seats
    assert client.draft_conversation() is None


@pytest.mark.parametrize("conflict", [450, "450", True, False, "invalid"])
def test_conflicting_secondary_queue_prevents_room_access(draft, conflict):
    draft.data["queueId"] = conflict
    state = draft.client.poll()
    assert not draft_chat.ready(state) and not state.match_seats
    assert draft.client.draft_conversation() is None
    draft.client._session.post.assert_not_called()


@pytest.mark.parametrize("invalid", [
    "draft-A@other.example", "draft-a@champ.example", "draft-A@", "draft-A@@champ.example",
    "draft-A%2540champ.example", "draft-A%2Fother", "draft-A\n", "../draft-A",
])
def test_nonmatching_or_unsafe_room_cannot_be_used(draft, invalid):
    assert draft_chat.ready(draft.client.poll())
    draft.room["id"] = invalid
    with pytest.raises(game._LCUError):
        draft.client.draft_conversation()
    draft.client._session.post.assert_not_called()


def test_short_id_cannot_override_a_conflicting_jid(draft):
    draft.room.update(id="draft-A", jid="draft-A@another.example")
    assert draft_chat.ready(draft.client.poll())
    with pytest.raises(game._LCUError):
        draft.client.draft_conversation()
    draft.client._session.post.assert_not_called()


def test_multiple_compatible_conversations_remain_ambiguous(draft):
    draft.conversations.append(dict(type="championSelect", id="draft-A%40champ.example"))
    assert draft_chat.ready(draft.client.poll())
    with pytest.raises(game._LCUError):
        draft.client.draft_conversation()
    draft.client._session.post.assert_not_called()


@pytest.mark.parametrize("change", [dict(queueId="450"), dict(gameId=18),
                                   dict(chatDetails={"chatRoomName": "draft-B"})])
def test_final_revalidation_rejects_changed_draft_after_placeholders(draft, change):
    draft.selection["queueId"] = "0"
    assert draft_chat.ready(draft.client.poll())
    room = draft.client.draft_conversation()
    draft.selection.update(change)
    with pytest.raises(game.DraftChanged):
        draft.client.post_draft_report(room, BODY, lambda: True)
    draft.client._session.post.assert_not_called()


@pytest.mark.parametrize("body", [
    BODY.replace("\n", space) for space in ("", " ", r"\n", "\r", "\r\n", "\n\n", "\u2028")
] + [
    None, b"body", "", "【海克斯选人】测试", BODY + " ", BODY + "\n", BODY + "\x00",
    BODY + "\n/all test", BODY[:-1], BODY.rsplit("\n", 1)[0], BODY.replace("4楼", "1楼"),
    BODY.replace("2楼", "2楼\u200b"), BODY.replace("战绩暂缺", "自定义文字"),
    BODY.replace("战绩暂缺", "战绩暂缺\t"), "x" * (game.DRAFT_CHAT_LIMIT + 1),
])
def test_report_rejects_wrong_seat_count_or_arbitrary_text_before_post(draft, body):
    assert draft_chat.ready(draft.client.poll())
    room = draft.client.draft_conversation()
    with pytest.raises(game.DraftChanged):
        draft.client.post_draft_report(room, body, lambda: True)
    draft.client._session.post.assert_not_called()
