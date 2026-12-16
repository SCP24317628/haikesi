"""F8 via the real controller and the F6 suite's isolated LCU, keyboard and clipboard."""
from copy import copy

import pytest

from haikesi import draft_chat, game, live
from test_draft_chat import scenario
from test_f6_roundtrip import TAB, match
from test_report_clipboard import SECRET, TEXT, sim, wide
from test_report_hotkey import F6, deliver, keys


F8 = 0x77


@pytest.fixture
def coach(match, monkeypatch):
    send = draft_chat.send_coach
    monkeypatch.setattr(draft_chat, "send_coach", lambda initial, store, active: send(
        initial, store, active, client_factory=lambda _: match.room.client))

    def forbidden(*args, **kwargs):
        pytest.fail("F8 must never fetch personal histories or send an F6 report")

    monkeypatch.setattr(game.GameClient, "draft_history", forbidden)
    monkeypatch.setattr(draft_chat, "send_report", forbidden)
    snapshot = live._snapshot()
    snapshot["allPlayers"].extend(
        dict(summonerName=f"enemy{i}", championId=hid, team="CHAOS")
        for i, hid in enumerate(("54", "103", "22", "115", "99")))
    monkeypatch.setattr(live, "_snapshot", lambda: snapshot)
    yield match
    assert not any("/lol-match-history/" in path or "/lol-summoner/v1/summoners/" in path
                   for path in match.room.requests)


def press_f8(m, binding, *, native_first=False):
    assert binding.registered and binding.vk == F8
    m.advance(250)
    timestamp = m.keys.ms
    m.keys.down.add(F8)
    if native_first:
        assert deliver(binding, timestamp, vk=F8)
    m.c.poll_guide_keys()
    assert deliver(binding, timestamp, vk=F8)
    m.advance(40)
    m.keys.down.remove(F8)
    m.c.poll_guide_keys()
    assert deliver(binding, timestamp, vk=F8)  # A delayed duplicate must not queue more work.


def check_advice(lines, label):
    assert len(lines) == 1
    line, = lines
    heading, separator, advice = line.partition("｜")
    assert heading == label and separator and line.isprintable()
    assert advice.count("。") == 3 and advice.endswith("。")
    assert 40 <= len(line) and len(line.encode("utf-8")) <= 235
    assert not any(token in line for token in (
        "/", "楼", "胜率", "KDA", "海斗综合分", "战绩暂缺", "user-", "fake", "enemy", SECRET))


def draft_advice(m, *, native_first=False):
    assert not m.c.match_coach_key.registered
    assert not deliver(m.c.report_key, m.keys.ms, vk=F8)
    assert not deliver(m.c.draft_coach_key, m.keys.ms, vk=F6)
    press_f8(m, m.c.draft_coach_key, native_first=native_first)
    m.run("champ-select-report")
    assert len(m.room.posts) == 1 and not m.work
    url, options = m.room.posts[0]
    assert url.endswith("/conversations/draft-A@champ-select.pvp.net/messages")
    assert options["json"]["type"] == "chat"
    check_advice(options["json"]["body"].split("\n"), "补位建议")
    assert m.c.draft_intent is None and not m.chat.messages


@pytest.mark.parametrize("paste", [True, False])
def test_f8_draft_then_in_game_only_on_a_second_physical_press(coach, paste):
    m, c = coach, coach.c
    if not paste:
        m.chat.clipboard.replace({TEXT: wide(SECRET), 2: b"image"})
    draft_advice(m, native_first=paste)
    m.enter()
    assert {call.args[-1] for call in m.keys.user.RegisterHotKey.call_args_list} == {F6, 0x76, F8}
    assert not c.draft_coach_key.registered and c.match_coach_key.registered
    assert not deliver(c.match_coach_key, m.keys.ms, vk=F8, ident=c.draft_coach_key.ident)
    assert not deliver(c.match_key, m.keys.ms, vk=F8)
    assert not deliver(c.match_coach_key, m.keys.ms, vk=F6)
    assert not m.work and not m.chat.messages and c.match_request is None
    press_f8(m, c.match_coach_key, native_first=not paste)
    assert c.match_request.coach and not c.match_request.automatic
    m.run("match-report")
    assert not c.countdown
    for _ in range(16):
        if c.input_job is None:
            break
        m.step()
    m.advance(600)
    c.tick()
    assert not c.input_job and not c.match_request and not c.restore_job and not m.work
    assert not m.keys.down and m.chat.edit is None and len(m.room.posts) == 1
    assert all(line.startswith("/team ") for line in m.chat.messages)
    check_advice([line.removeprefix("/team ") for line in m.chat.messages], "团战建议")
    assert all(word in m.chat.messages[0] for word in ("奥恩", "布隆", "对面远程消耗强", "分散站", "金克丝"))
    assert m.chat.pastes == int(paste) and m.chat.clipboard.content() == wide(SECRET)
    if not paste:
        assert m.chat.clipboard.content(2) == b"image" and not m.chat.clipboard.writes


@pytest.mark.parametrize("change", [None, "bench", "teammate"])
def test_only_a_still_available_mage_may_be_suggested_for_the_same_draft(coach, change):
    m, c = coach, coach.c
    m.room.lobby.update(benchEnabled=True, benchChampions=[{"championId": 115}])
    c.events.game.emit(m.room.client.poll())

    def on_read(path):
        if path == game._CHATS and m.room.requests.count(path) == 2:
            if change == "bench":
                m.room.lobby["benchChampions"].clear()
            elif change == "teammate":
                m.room.lobby["myTeam"][1]["championId"] = 164

    m.room.on_read = on_read
    press_f8(m, c.draft_coach_key)
    m.run("champ-select-report")
    assert m.room.requests.count(game._CHATS) == 2
    assert not m.work and not c.draft_intent
    if change:
        assert not m.room.posts
    else:
        assert len(m.room.posts) == 1
        text = m.room.posts[0][1]["json"]["body"]
        check_advice(text.split("\n"), "补位建议")
        assert "补魔法伤害" in text and "备选可拿吉格斯" in text


def test_manual_f8_does_not_replace_an_existing_failed_f6_intent(match, monkeypatch):
    m, c = match, match.c
    # Each request closes its own client. The synthetic session records both posts.
    client = copy(m.room.client)
    send = draft_chat.send_coach
    monkeypatch.setattr(draft_chat, "send_coach", lambda initial, store, active: send(
        initial, store, active, client_factory=lambda _: client))
    m.room.status = 403
    m.draft()
    pending = c.draft_intent
    assert pending and pending.failed
    m.room.status = 201
    press_f8(m, c.draft_coach_key)
    m.run("champ-select-report")
    assert len(m.room.posts) == 2 and c.draft_intent is pending and pending.failed
    check_advice(m.room.posts[1][1]["json"]["body"].split("\n"), "补位建议")
    m.enter()
    m.run("match-report")
    assert c.countdown and c.match_request.automatic and not c.match_request.coach
    m.advance(3001)
    c.tick()
    m.finish()
    assert all("阵容分析" not in line and "团战建议" not in line for line in m.chat.messages)


@pytest.mark.parametrize("status", [None, 201, 204, 403, 500])
def test_f8_never_schedules_an_opening_replay_even_on_rejection(coach, status):
    m, c = coach, coach.c
    if status is not None:
        m.room.status = status
        draft_advice(m)
    m.enter()
    for delay in (100, 3000, 12000):
        m.advance(delay)
        c.tick()
        assert not m.work and not c.match_request and not c.countdown and not c.draft_intent
    assert len(m.room.posts) == int(status is not None)
    assert not m.chat.messages and m.chat.edit is None and not m.chat.clipboard.writes


@pytest.mark.parametrize("phase", ["draft", "match"])
def test_report_switch_disables_f8_and_drops_pending_work(coach, phase):
    m, c = coach, coach.c
    if phase == "match":
        m.enter()
    key = c.match_coach_key if phase == "match" else c.draft_coach_key
    press_f8(m, key)
    c.view.options["report_enabled"] = False
    c.apply_settings()
    assert not key.registered and not deliver(key, m.keys.ms, vk=F8)
    m.run("match-report" if phase == "match" else "champ-select-report")
    assert not m.room.posts and not m.chat.messages and m.chat.edit is None
    assert not c.input_job and not c.countdown and not c.draft_intent


@pytest.mark.parametrize("phase", ["draft", "match"])
def test_f8_conflict_keeps_f6_and_does_not_consume_the_key(coach, phase):
    m, c = coach, coach.c
    if phase == "match":
        m.enter()
    m.keys.user.RegisterHotKey.side_effect = lambda _hwnd, _ident, _mods, vk: vk != F8
    c.apply_settings()
    coach_key, stats_key = ((c.match_coach_key, c.match_key) if phase == "match"
                            else (c.draft_coach_key, c.report_key))
    assert stats_key.registered and not coach_key.registered
    m.keys.down.add(F8)
    c.poll_guide_keys()
    assert not deliver(coach_key, m.keys.ms, vk=F8)
    m.keys.down.remove(F8)
    c.poll_guide_keys()
    assert not m.work and not m.room.posts and not m.chat.messages


def test_tab_prevents_f8_and_never_replays_it_after_release(coach):
    m, c = coach, coach.c
    m.enter()
    m.keys.down.add(TAB)
    c.poll_guide_keys()
    assert c.detail.isVisible()
    press_f8(m, c.match_coach_key)
    m.keys.down.remove(TAB)
    c.poll_guide_keys()
    assert not c.detail.isVisible()
    m.advance(1000)
    c.tick()
    assert not m.work and not m.chat.messages and m.chat.edit is None


def test_tab_after_f8_does_not_reopen_chat_or_send_a_second_line(coach):
    m, c = coach, coach.c
    m.enter()
    press_f8(m, c.match_coach_key)
    m.run("match-report")
    for _ in range(5):
        m.step()
    assert c.input_job is None and m.chat.pastes == 1
    assert len(m.chat.messages) == 1 and m.chat.messages[0].startswith("/team 团战建议｜")
    m.keys.down.add(TAB)
    c.poll_guide_keys()
    m.keys.down.remove(TAB)
    c.poll_guide_keys()
    m.advance(12000)
    c.tick()
    assert not c.input_job and not c.match_request and not c.restore_job
    assert not m.work and len(m.chat.messages) == 1 and m.chat.edit is None
    assert m.chat.clipboard.content() == wide(SECRET)
