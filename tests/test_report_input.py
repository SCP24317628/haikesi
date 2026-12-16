"""Step-by-step in-game report input against a fake desktop and clipboard only."""
import ctypes
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from haikesi import match_chat as chat
from haikesi.game import DraftSeat, GameState


GAME, OWNER = 111, 222
MESSAGE = ("海克斯近50场 胜率/KDA 凯特琳 千里马 52%/4.75 | 卡蜜尔 上等马 23场35%/3.15 | "
           "吉格斯 暂无 | 厄运小姐 暂无 | 蒙多医生 暂无")
ENTER = [[(0, 0x1C, 8)], [(0, 0x1C, 10)]]
PASTE = [[(0, 0x1D, 8), (0, 0x2F, 8)], [(0, 0x2F, 10), (0, 0x1D, 10)]]
SCAN_TO_VK = {0x1C: 13, 0x1D: 17, 0x2F: 86}


@pytest.fixture
def desktop(monkeypatch):
    team = tuple(DraftSeat(i, hid) for i, hid in enumerate(("51", "164", "115", "21", "36")))
    state = GameState(connected=True, is_hex=True, in_game=True, phase="InProgress",
                      queue_id=2400, game_id="99", hero_id="51", match_seats=team)
    req = chat.Request(state, (GAME, 77, "game.exe", 1234), 999., 50)
    d = SimpleNamespace(request=req, target=req.target, foreground=GAME, active=True, keys=set(),
                        gui=dict(active=GAME, focus=GAME), gui_ok=True, batches=[], accepted=None)
    d.lease = Mock()
    d.lease.current.return_value = d.lease.restore.return_value = True
    d.clipboard = Mock(return_value=d.lease)

    def gui_info(thread, ptr):
        assert thread == 0
        for field, value in d.gui.items():
            setattr(ptr._obj, field, value)
        return d.gui_ok

    def write(n, events, size):
        assert n == len(events) > 0 and size == ctypes.sizeof(chat._Input)
        if ctypes.sizeof(ctypes.c_long) == 4:  # Native Win32 INPUT layout.
            assert size == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        assert all(e.kind == 1 and e.payload.keyboard.time == e.payload.keyboard.extra == 0
                   for e in events)
        d.batches.append([(k.vk, k.scan, k.flags) for k in (e.payload.keyboard for e in events)])
        count, d.accepted = d.accepted, None
        written = len(events) if count is None else count
        assert 0 <= written <= len(events)
        for vk, scan, flags in d.batches[-1][:written]:
            assert vk == 0 and flags in (4, 6, 8, 10)
            if flags & 8:
                vk = SCAN_TO_VK[scan]
                if flags & 2:
                    d.keys.remove(vk)
                else:
                    assert vk not in d.keys
                    d.keys.add(vk)
        return written

    # Exercise the actual ctypes wrapper with only a simulated user32.
    user = SimpleNamespace(GetAsyncKeyState=lambda vk: 0x8000 if vk in d.keys else 0,
                           SendInput=Mock(side_effect=write),
                           GetGUIThreadInfo=gui_info)
    monkeypatch.setattr(chat, "ctypes", SimpleNamespace(windll=SimpleNamespace(user32=user),
                                                       POINTER=ctypes.POINTER, c_int=ctypes.c_int,
                                                       sizeof=ctypes.sizeof, byref=ctypes.byref))
    monkeypatch.setattr(chat, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chat, "monotonic", count(100).__next__)
    monkeypatch.setattr(chat, "open_report", d.clipboard)
    monkeypatch.setattr(chat, "game_target", lambda: d.target)
    monkeypatch.setattr(chat.win, "foreground_window", lambda: d.foreground)
    d.start = lambda message=MESSAGE: chat.submit(req, message, lambda: d.active, OWNER)
    return d


def advance_to(submission, stage):
    for _ in range(5):
        if submission.stage == stage and not submission.held_vks:
            return
        delay = submission.advance()
        assert type(delay) is int and delay > 0
    pytest.fail(f"Did not reach {stage}")


@pytest.mark.parametrize("path", ["paste", "keyboard"])
def test_distinct_open_body_and_submit_steps(desktop, path):
    d = desktop
    if path == "keyboard":
        d.clipboard.return_value = None
    s = d.start()
    assert not d.batches and not d.clipboard.called
    assert s.advance() == 60 and s.held_vks == frozenset({13})
    assert s.advance() == 230 and not s.held_vks
    assert d.batches == ENTER and not d.clipboard.called
    if path == "paste":
        assert s.advance() == 60 and s.held_vks == frozenset({17, 86})
    assert s.advance() == 260 and not s.held_vks
    command = "/team " + MESSAGE
    d.clipboard.assert_called_once_with(OWNER, command)
    body = PASTE if path == "paste" else [[(0, ord(c), flag) for c in command for flag in (4, 6)]]
    assert d.batches == ENTER + body
    assert s.advance() == 60 and s.held_vks == frozenset({13})
    result = s.advance()
    assert result.code == path + "_attempted" and result.attempted
    assert s.advance() is result and s.cancel() is result
    assert d.batches == ENTER + body + ENTER and not d.keys and not s.held_vks
    assert s.restore() and s.restore()
    if path == "paste":
        assert d.lease.method_calls == [call.current(), call.current(), call.restore()]
    else:
        assert not d.lease.method_calls


def test_single_player_custom_report_still_targets_own_team(desktop):
    state = desktop.request.state
    state.match_seats, state.queue_id, state.custom_game = state.match_seats[:1], 3270, True
    text = "海克斯匹配近20场 胜率/KDA 凯特琳 战绩暂缺"
    s = desktop.start(text)
    advance_to(s, "send")
    desktop.clipboard.assert_called_once_with(OWNER, "/team " + text)
    assert s.advance() == 60
    assert s.advance().code == "paste_attempted" and s.restore()
    assert desktop.batches == ENTER + PASTE + ENTER


@pytest.mark.parametrize("stage", ["body", "send"])
def test_native_edit_gaining_focus_during_clipboard_check_cancels(desktop, stage):
    d = desktop
    s = d.start()
    advance_to(s, stage)
    before = list(d.batches)
    def changed():
        d.gui["focus"] = GAME + 1
        return True
    d.lease.current.side_effect = changed
    assert s.advance().code == stage + "_cancelled"
    assert d.batches == before and s.restore()
    d.lease.restore.assert_called_once()


@pytest.mark.parametrize("bad", ["/all " + MESSAGE, MESSAGE + "\n", MESSAGE + "\0", MESSAGE + "/w x",
                                 MESSAGE + "|卡莎", MESSAGE.replace("海克斯", "海克斯匹配"),
                                 MESSAGE.replace("近50场", "近0场")])
def test_validation_precedes_any_input_or_clipboard_access(desktop, bad):
    with pytest.raises(ValueError):
        desktop.start(bad)
    assert not desktop.clipboard.called and not desktop.batches


@pytest.mark.parametrize("stage", ["open", "body", "send"])
@pytest.mark.parametrize("change", ["cancel", "foreground", "target", "focus", "active", "caret",
                                    "menu", "move", "gui-failed"])
def test_focus_and_context_rechecked_before_each_batch(desktop, stage, change):
    d = desktop
    s = d.start()
    advance_to(s, stage)
    before = list(d.batches)
    if change == "cancel":
        d.active = False
    elif change == "foreground":
        d.foreground = GAME + 1
    elif change == "target":
        # The same HWND might have been reused by a new process.
        d.target = (GAME, 77, "game.exe", 1235)
    elif change == "gui-failed":
        d.gui_ok = False
    else:
        d.gui[change] = GAME + 1
    result = s.advance()
    assert result.code == stage + "_cancelled" and result.attempted == bool(before)
    assert s.advance() is result and s.restore()
    assert d.batches == before
    assert d.clipboard.called == (stage == "send")
    assert d.lease.restore.called == (stage == "send")


@pytest.mark.parametrize("stage", ["open", "body", "send"])
@pytest.mark.parametrize("vk", [0x0D, 0x1B, 0x09, 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x56])
def test_chat_navigation_or_held_modifier_cancels_permanently(desktop, stage, vk):
    s = desktop.start()
    advance_to(s, stage)
    before = list(desktop.batches)
    desktop.keys.add(vk)
    result = s.advance()
    desktop.keys.clear()
    assert result.code == stage + "_cancelled"
    assert s.advance() is result and s.restore()
    assert desktop.batches == before


@pytest.mark.parametrize("stage", ["body", "send"])
def test_user_replaced_clipboard_never_falls_back_or_submits(desktop, stage):
    d = desktop
    s = d.start()
    advance_to(s, stage)
    d.lease.current.return_value = False
    result = s.advance()
    assert result.code == "clipboard_changed" and result.attempted
    assert s.advance() is result and s.restore()
    assert d.batches == (ENTER if stage == "body" else ENTER + PASTE)
    d.lease.restore.assert_called_once_with()
    d.clipboard.assert_called_once()


@pytest.mark.parametrize("event", ["focus", "foreground", "cancel", "modifier"])
def test_recheck_after_opening_clipboard(desktop, event):
    d = desktop

    def acquire(_owner, _command):
        if event == "focus":
            d.gui["focus"] = 333
        elif event == "foreground":
            d.foreground = 333
        elif event == "cancel":
            d.active = False
        else:
            d.keys.add(0x10)
        return d.lease

    d.clipboard.side_effect = acquire
    s = d.start()
    advance_to(s, "body")
    assert s.advance().code == "body_cancelled" and s.restore()
    assert d.batches == ENTER
    d.lease.restore.assert_called_once_with()


@pytest.mark.parametrize("edge,written", [("down", 0), ("down", 1), ("up", 0), ("up", 1)])
def test_partial_paste_releases_only_synthetic_keys_never_repeats(desktop, edge, written):
    d = desktop
    s = d.start()
    advance_to(s, "body")
    if edge == "up":
        assert s.advance() == 60
    d.accepted = written
    result = s.advance()
    assert result.code == "body_incomplete" and result.attempted
    if edge == "down":
        expected = [PASTE[0]] + ([[(0, 0x1D, 10)]] if written else [])
    else:
        expected = PASTE + [PASTE[1][written:]]
    assert s.advance() is result and s.restore()
    assert d.batches == ENTER + expected and not d.keys and not s.held_vks
    d.lease.restore.assert_called_once_with()


@pytest.mark.parametrize("stage", ["open", "body", "send"])
@pytest.mark.parametrize("written", [0, 1])
def test_partial_keyboard_input_never_replays_or_sends_after_failure(desktop, stage, written):
    d = desktop
    d.clipboard.return_value = None
    s = d.start()
    advance_to(s, stage)
    if stage != "body" and written:
        # Accept only the press, then reject the first key-up.
        assert s.advance() == 60
        d.accepted = 0
    else:
        d.accepted = written
    result = s.advance()
    assert result.code == stage + "_incomplete"
    assert result.attempted == (stage != "open" or bool(written))
    assert s.advance() is result and s.restore()
    before = {"open": 0, "body": 2, "send": 3}[stage]
    extra = [] if not written else ([[(0, ord("/"), 6)]] if stage == "body" else [ENTER[1], ENTER[1]])
    assert d.batches[before+1:] == extra and not d.keys and not s.held_vks
    assert not d.lease.method_calls


def test_busy_restore_can_retry_without_another_message(desktop):
    d = desktop
    d.lease.restore.side_effect = [False, True]
    s = d.start()
    advance_to(s, "send")
    assert s.advance() == 60
    result = s.advance()
    assert not s.restore()
    assert s.advance() is result and s.restore() and s.restore()
    assert d.lease.restore.call_count == 2
    assert d.batches == ENTER + PASTE + ENTER


@pytest.mark.parametrize("path", ["complete", "cancel", "partial", "error"])
def test_never_restore_original_under_queued_paste(desktop, monkeypatch, path):
    d = desktop
    clock = Mock(return_value=45.)
    monkeypatch.setattr(chat, "monotonic", clock)
    s = d.start()
    advance_to(s, "body")
    if path == "partial":
        d.accepted = 1
        assert s.advance().code == "body_incomplete"
    elif path == "error":
        monkeypatch.setattr(chat, "_write", Mock(side_effect=OSError()))
        with pytest.raises(OSError):
            s.advance()
    else:
        assert s.advance() == 60
        if path == "cancel":
            assert s.cancel().code == "body_cancelled" and not s.held_vks
        else:
            clock.return_value += .06
            assert s.advance() == 260
            clock.return_value += .26
            assert s.advance() == 60
            clock.return_value += .06
            assert s.advance().code == "paste_attempted"
    assert not s.restore()
    clock.return_value = 45.49
    assert not s.restore() and not d.lease.restore.called
    clock.return_value = 45.51
    assert s.restore() and s.restore()
    d.lease.restore.assert_called_once()


@pytest.mark.parametrize("paste", [True, False])
def test_timer_and_observable_key_states(desktop, paste):
    d = desktop
    if not paste:
        d.clipboard.return_value = None
    s = d.start()
    elapsed, timeline = 0, []
    for _ in range(6):
        result = s.advance()
        assert type(s.held_vks) is frozenset and s.held_vks == d.keys
        assert not chat.busy(ignore=s.held_vks) and chat.busy() == bool(s.held_vks)
        timeline.append((elapsed, sorted(d.keys)))
        if isinstance(result, chat.Outcome):
            break
        elapsed += result
    if paste:
        assert timeline == [(0, [13]), (60, []), (290, [17, 86]), (350, []), (610, [13]), (670, [])]
    else:
        assert timeline == [(0, [13]), (60, []), (290, []), (550, [13]), (610, [])]
    assert result.attempted and s.restore()


@pytest.mark.parametrize("stage", ["open", "body", "send"])
@pytest.mark.parametrize("event", ["esc", "focus", "switch", "cancel", "shutdown"])
def test_abort_during_key_hold_only_releases_accepted_keys(desktop, stage, event):
    d = desktop
    s = d.start()
    advance_to(s, stage)
    assert s.advance() == 60
    held = frozenset({17, 86} if stage == "body" else {13})
    assert s.held_vks == held
    before = list(d.batches)
    if event == "esc":
        d.keys.add(0x1B)
        assert chat.busy(ignore=held)
        s.cancel()
    elif event == "focus":
        d.gui["focus"] = GAME + 1
        s.advance()
    elif event == "switch":
        d.active = False
        d.foreground = GAME + 1
        s.advance()
    elif event == "cancel":
        s.cancel()
    else:
        assert s.restore()
    assert not s.held_vks and d.keys == ({0x1B} if event == "esc" else set())
    assert s.advance() is s.cancel() and s.restore()
    assert d.batches == before + [(PASTE if stage == "body" else ENTER)[1]]


@pytest.mark.parametrize("stage", ["open", "body", "send"])
def test_transient_keyup_exception_keeps_only_outstanding_releases(desktop, monkeypatch, stage):
    d = desktop
    s = d.start()
    advance_to(s, stage)
    assert s.advance() == 60
    before = list(d.batches)
    original = chat._write
    failed = Mock(side_effect=OSError("simulated"))
    monkeypatch.setattr(chat, "_write", failed)
    result = s.advance()
    assert result.code == stage + "_incomplete" and result.attempted
    assert not s.restore() and s.held_vks == d.keys and s.held_vks
    for args, _ in failed.call_args_list:
        assert all(event.payload.keyboard.flags == 10 for event in args[0])
    monkeypatch.setattr(chat, "_write", original)
    assert s.restore() and not s.held_vks and not d.keys
    assert d.batches == before + [(PASTE if stage == "body" else ENTER)[1]]
    assert s.advance() is result


def test_partial_paste_release_during_shutdown_retries_only_control_up(desktop):
    d = desktop
    s = d.start()
    advance_to(s, "body")
    assert s.advance() == 60
    d.accepted = 1
    assert s.cancel().attempted and s.held_vks == frozenset({17})
    assert s.restore() and not s.held_vks
    assert d.batches == ENTER + PASTE + [[(0, 0x1D, 10)]]


def test_exception_after_successful_keydown_still_releases_keys(desktop, monkeypatch):
    d = desktop
    s = d.start()
    advance_to(s, "body")
    monkeypatch.setattr(chat, "monotonic", Mock(side_effect=RuntimeError("simulated")))
    with pytest.raises(RuntimeError):
        s.advance()
    assert not s.held_vks and not d.keys and d.batches == ENTER + PASTE
    assert s.advance().code == "input_error"
