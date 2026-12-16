"""Synthetic F6 workflow. Neither input events nor chat messages leave the test."""
import ctypes
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from haikesi import live, match_chat as chat
from haikesi.app import HotkeyFilter
from haikesi.data import DataStore
from haikesi.draft_chat import Result
from haikesi.draft_stats import Stats
from haikesi.game import DraftSeat, GameState
from haikesi.runtime import Settings, resources
from haikesi.vision import window as win
from test_draft_chat_ui import ui, selection
from test_guide_shortcuts import keys, deliver


def game():
    draft = selection()
    return replace(draft, phase="InProgress", in_game=True, draft_room="", draft_seats=(),
                   match_seats=draft.draft_seats)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("report"), client=object())


@pytest.fixture
def message(store):
    return chat.format_match_report(game().match_seats, [Stats(50, 30-i, 3.25) for i in range(5)],
                                    store, 50)


@pytest.mark.parametrize("local", ["164", "147"])
@pytest.mark.parametrize("key,allowed", [
    ("Character_Seraphine_Name", True),
    ("Character_Unknown_Name", False),
    ("Character_Annie_Name", False),
])
def test_both_reports_verify_a_mixed_live_roster(monkeypatch, store, local, key, allowed):
    # The Live Client and gameflow can list the same players in different orders.
    ids = ["147", "105", "164", "115", "202"]
    state = replace(game(), hero_id=local, team_ids=ids,
                    match_seats=tuple(DraftSeat(i, h) for i, h in enumerate(ids)))
    heroes = store.heroes()
    players = [{"riotId": "test-" + h, "team": "ORDER", "championName": heroes[h]["nick"],
                "rawChampionName": key if h == "147" else "game_character_displayname_" + heroes[h]["alias"]}
               for h in ("202", "164", "115", "105", "147")]
    players.append({"riotId": "other", "team": "CHAOS", "rawChampionName": "Character_Teemo_Name"})
    monkeypatch.setattr(live, "_snapshot", lambda: {"activePlayer": {"riotId": "test-" + local},
                                                    "allPlayers": players})
    history = Mock(return_value=Stats(50, 29, 5.1, 3320))
    monkeypatch.setattr(chat, "_one_history", history)
    coach = chat.prepare_coach(state, store, lambda: True)
    history.assert_not_called()
    report = chat.prepare(state, store, 50, object(), lambda: True)
    if allowed:
        assert len(chat.team_commands(report.text)) == 5 and "萨勒芬妮" in report.text
        assert chat.team_commands(coach.text, coach=True) == ("/team " + coach.text,)
        assert history.call_count == 5
    else:
        assert report.status == coach.status == chat.NO_TEAM
        assert not report.text and not coach.text
        history.assert_not_called()


def test_f6_plain_key_no_ctrl_no_alt_no_repeat(keys):
    callback = Mock()
    key = HotkeyFilter(callback, 0x4850)
    assert key.register("F6")
    keys.user.RegisterHotKey.assert_called_once_with(None, 0x4850, 0x4000, 0x75)
    assert not deliver(key, vk=0x73)  # F4 must keep controlling the camera
    for mods in (1,2,4,8):
        assert not deliver(key, modifiers=mods)
    assert deliver(key)
    key.unregister()
    assert not deliver(key)
    callback.assert_called_once_with()


@pytest.mark.parametrize("name", ["F4", "F7", "Tab", "P"])
def test_invalid_rebinding_also_releases_the_previous_f6(keys, name):
    callback = Mock()
    key = HotkeyFilter(callback, 0x4850, poll_fallback=True)
    assert key.register("F6")
    keys.user.GetAsyncKeyState.reset_mock()
    assert not key.register(name)
    keys.down.add(0x75)
    assert not deliver(key)
    key.poll_guide()
    keys.user.RegisterHotKey.assert_called_once_with(None, 0x4850, 0x4000, 0x75)
    keys.user.UnregisterHotKey.assert_called_once_with(None, 0x4850)
    keys.user.GetAsyncKeyState.assert_not_called()
    callback.assert_not_called()


def test_legacy_f6_guide_not_in_conflict(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"hotkey":"F6"}')
    assert "hotkey" not in Settings(tmp_path).values
    assert path.read_text() == '{"hotkey":"F6"}'


def test_guard_ignores_held_enter_and_resets_for_esc_or_next_game():
    guard = chat.ChatGuard()
    for _ in range(15):
        guard.poll("1", True, False)
        assert guard.editing
    guard.poll("1", False, False)
    guard.poll("1", True, False)
    assert not guard.editing
    guard.poll("1", False, False)
    guard.poll("1", True, False)
    guard.poll("1", False, True)
    assert not guard.editing
    guard.poll("1", True, False)
    guard.poll("2", False, False)
    assert not guard.editing


@pytest.mark.parametrize("change", [dict(connected=False),dict(is_hex=False),dict(phase="GameStart"),
                                     dict(phase="Reconnect"),dict(in_game=False),dict(queue_id=450),
                                     dict(game_id=""),dict(match_seats=()),dict(hero_id="1")])
def test_only_verified_teams_can_prepare(change):
    assert not chat.ready(replace(game(), **change))


@pytest.mark.parametrize("invalid", [None, "before", "after", "end", "missing", "cancel"])
def test_verify_visible_allies_before_and_after(monkeypatch, store, invalid):
    state = game()
    team = {"allies": state.team_ids[1:][::-1], "game_time": 60}
    read = Mock(side_effect=[{} if invalid == "before" else team,
                             {} if invalid == "after" else dict(team, result="win" if invalid == "end" else "")])
    monkeypatch.setattr(chat, "LiveReader", lambda store: SimpleNamespace(read=read))
    history = Mock(return_value=None if invalid == "missing" else Stats(39,20,3.5))
    monkeypatch.setattr(chat, "_one_history", history)
    monkeypatch.setattr(chat, "submit", lambda *args: pytest.fail("Worker must never send"))
    client = object()
    result = chat.prepare(state, store, 50, client, lambda: invalid != "cancel")
    assert bool(result.text) == (invalid is None)
    if invalid in ("before","cancel"):
        assert not history.called
    else:
        assert history.call_count == 5
        assert {call.args[1] for call in history.call_args_list} == set(state.match_seats)
    if not invalid:
        assert result.valid_count == 5
        assert result.text.count("\n")==4 and "千里马" in result.text and "纯牛马" in result.text
        assert "楼" not in result.text
        assert [line.split(" ", 1)[0] for line in result.text.split("\n")] == [
            "奥恩", "布隆", "凯特琳", "金克丝", "德莱文"]


@pytest.mark.parametrize("bad", ["/all hello", "\n", "\r", "\t", "/w x", "/party x", "Ａ", "长"*130])
def test_no_command_injection_or_extra_lines(message, bad):
    with pytest.raises(ValueError):
        chat.team_commands(message + bad)


@pytest.mark.parametrize("scenario", ["ok","partial","focus","target","cancel","shift","caret"])
def test_once_per_seat_never_retries(monkeypatch, message, scenario):
    handle = 111
    request = chat.Request(game(), (handle,), 999., 50)
    observed = []
    def submit(n, events, size):
        assert n == len(events) and size == ctypes.sizeof(chat._Input)
        if ctypes.sizeof(ctypes.c_void_p) == 8 and ctypes.sizeof(ctypes.c_long)==4:
            assert size == 40
        for event in events:
            key = event.payload.keyboard
            assert event.kind == 1 and key.vk == 0
            assert ((key.scan == 0x1C and key.flags in (8, 10) and n == 1)
                    or (key.scan and key.flags in (4, 6)))
            if not key.flags & 2:
                observed.append("\r" if key.flags == 8 else chr(key.scan))
        return n-1 if scenario=="partial" and n > 2 else n
    user = Mock()
    user.GetClipboardSequenceNumber.return_value = 1000
    user.SendInput.side_effect=submit
    user.GetAsyncKeyState.side_effect=lambda k: 0x8000 if scenario=="shift" and k==0x10 else 0
    def focus(_thread, pointer):
        data = pointer._obj
        data.active = data.focus = handle
        data.caret = 13 if scenario=="caret" else 0
        return True
    user.GetGUIThreadInfo.side_effect=focus
    monkeypatch.setattr(chat, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=user),
                                                       POINTER=ctypes.POINTER, c_int=ctypes.c_int,
                                                       sizeof=ctypes.sizeof, byref=ctypes.byref))
    monkeypatch.setattr(chat, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chat, "monotonic", lambda: 100.)
    monkeypatch.setattr(chat, "open_report", Mock(return_value=None))
    monkeypatch.setattr(chat, "game_target", lambda: (112,) if scenario=="target" else request.target)
    monkeypatch.setattr(win, "foreground_window", lambda: 11 if scenario=="focus" else handle)
    submission = chat.submit(request, message, lambda: scenario!="cancel", 222)
    assert not user.SendInput.called and not chat.open_report.called
    result = submission.advance()
    if scenario in ("ok","partial"):
        assert result == 60 and observed == ["\r"]
        assert submission.advance() == 230 and not chat.open_report.called
        result = submission.advance()
        lines = message.split("\n")
        chat.open_report.assert_called_once_with(222, "/team " + lines[0])
        def decoded():
            return "".join(observed).encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        assert decoded() == "\r/team " + lines[0]
        if scenario == "ok":
            for i in range(len(lines)):
                if i:
                    assert result == 600
                    assert submission.advance() == 60
                    assert submission.advance() == 230
                    result = submission.advance()
                assert result == 260
                assert submission.advance() == 60
                result = submission.advance()
            assert result.code == "keyboard_attempted" and observed[-1] == "\r"
            assert decoded() == "".join("\r/team " + line + "\r" for line in lines)
            chat.open_report.assert_called_once()
        else:
            assert result.code == "body_incomplete" and "不会自动重发" in result.message
        assert result.attempted
    else:
        assert result.message == chat.STALE and not result.attempted and not chat.open_report.called
    assert submission.advance() is result and submission.restore()
    assert user.SendInput.call_count == {"ok": 25, "partial": 4}.get(scenario, 0)


@pytest.fixture
def playing(ui, monkeypatch, message):
    c = ui.c
    monkeypatch.setattr(win,"find_game_window",lambda:123)
    monkeypatch.setattr(win,"foreground_window",lambda:123)
    monkeypatch.setattr(win,"client_rect",lambda _:win.Rect(0,0,1920,1080))
    monkeypatch.setattr(chat,"game_target",lambda:(123,))
    monkeypatch.setattr(chat,"busy",lambda ignore=():False)
    monkeypatch.setattr(chat, "_clipboard_sequence", lambda: 1000)
    monkeypatch.setattr(c.match_notice, "present", Mock())
    monkeypatch.setattr(HotkeyFilter,"_down",staticmethod(lambda k:False))
    def enqueue(thread):
        if thread.name=="match-report":
            ui.pending.append(thread.run)
    monkeypatch.setattr("threading.Thread.start",enqueue)
    ui.job = Mock()
    ui.job.held_vks = frozenset()
    ui.job.advance.return_value = chat.Outcome("模拟输入", True, "paste_attempted")
    ui.job.restore.return_value = True
    ui.submit = Mock(return_value=ui.job)
    ui.prepare = Mock(return_value=Result("",message))
    monkeypatch.setattr(chat,"submit",ui.submit)
    monkeypatch.setattr(chat,"prepare",ui.prepare)
    c.events.game.emit(selection())
    assert ui.keys == {c.report_key:("F6",0), c.draft_coach_key:("F8",0)}
    c.events.game.emit(replace(game(),phase="GameStart"))
    assert c.match_key not in ui.keys and c.report_key not in ui.keys
    c.events.game.emit(game())
    c.observed_at = ui.clock()
    c.report_client = object()
    assert c.report_key not in ui.keys and ui.keys[c.match_key]==("F6",0)
    assert not ui.pending and not ui.submit.called
    return ui


def test_game_f6_once_and_cooldown_with_no_draft_send(playing):
    u,c = playing,playing.c
    c.report_key.callback()
    assert not u.pending
    c.match_key.callback()
    c.match_key.callback()
    assert len(u.pending)==1 and not u.submit.called
    u.pending.pop()()
    assert u.submit.call_count==1 and not u.worker.called
    c.match_key.callback()
    assert not u.pending
    u.clock.return_value+=11
    c.observed_at = u.clock()
    c.match_key.callback()
    assert len(u.pending)==1
    u.pending.pop()()
    assert u.submit.call_count==2


@pytest.mark.parametrize("change", ["end","newgame","disable","timeout","tab","esc","edit","shop",
                                     "change","worker","no_stats","stale"])
def test_cancel_game_send_if_context_changes(playing, monkeypatch, change):
    u,c=playing,playing.c
    c.match_key.callback()
    assert len(u.pending)==1
    if change=="end":
        c.events.game.emit(GameState())
    elif change=="newgame":
        c.events.game.emit(replace(game(), game_id="new"))
    elif change=="disable":
        c.view.options["report_enabled"]=False
        c.apply_settings()
    elif change=="timeout":
        u.clock.return_value+=13
        c.observed_at=u.clock()
    elif change=="tab":
        u.foreground.return_value=False
        c.tick()
        assert c.match_key not in u.keys
        u.foreground.return_value=True
        c.tick()
    elif change=="esc":
        monkeypatch.setattr(chat, "busy", lambda ignore=(): True)
        c.tick()
    elif change=="edit":
        c.chat_guard.editing=True
    elif change=="shop":
        c.last_shop_time=u.clock()
    elif change=="change":
        c.observed_state=replace(game(),match_seats=game().match_seats[::-1])
    elif change=="worker":
        u.prepare.side_effect=RuntimeError("synthetic failure")
    elif change=="no_stats":
        u.prepare.return_value=Result(chat.NO_STATS)
    elif change=="stale":
        u.clock.return_value+=4
    u.pending.pop()()
    assert not u.submit.called and c.match_request is None


def test_report_blocked_when_editing_or_conflicted(playing,monkeypatch):
    c=playing.c
    c.chat_guard.editing=True
    c.match_key.callback()
    assert not playing.pending and not playing.submit.called
    c.chat_guard.editing=False
    monkeypatch.setattr(HotkeyFilter,"register",lambda key,name:key is not c.match_key)
    c.apply_settings()
    assert "F6" not in c.view.hotkey_hint.text() and c.view.shortcut_conflicts == ["F6"]
    c.match_key.callback()
    assert not playing.pending and not playing.submit.called
