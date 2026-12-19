"""Synthetic F6 messages and key states. No native registration or desktop input."""
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from haikesi import app


F6 = 0x75
DRAFT, MATCH = 0x484E, 0x4850


@pytest.fixture
def keys(monkeypatch):
    state = SimpleNamespace(down=set(), ms=1000, user=Mock(), action=Mock())
    state.user.RegisterHotKey.return_value = True
    state.user.GetAsyncKeyState.side_effect = lambda vk: 0x8000 if vk in state.down else 0
    kernel = SimpleNamespace(GetTickCount=lambda: ctypes.c_int32(state.ms).value)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=state.user, kernel32=kernel), raising=False)
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: state.ms / 1000))
    return state


def deliver(key, ms, *, ident=None, vk=F6, modifiers=0):
    msg = wintypes.MSG()
    msg.message = 0x312
    msg.wParam = key.ident if ident is None else ident
    msg.lParam = (vk << 16) | modifiers
    msg.time = ms & 0xffffffff
    return key.nativeEventFilter(None, ctypes.addressof(msg))[0]


@pytest.mark.parametrize("ident", [DRAFT, MATCH])
@pytest.mark.parametrize("path", ["poll-only", "native-only", "poll-first", "native-first"])
def test_one_report_per_press_even_with_missed_or_repeated_messages(keys, ident, path):
    key = app.HotkeyFilter(keys.action, ident, poll_fallback=True)
    assert key.register("F6")
    keys.user.RegisterHotKey.assert_called_once_with(None, ident, 0x4000, F6)
    keys.ms += 40
    keys.down.add(F6)
    if path in ("poll-only", "poll-first"):
        key.poll_guide()
    if path != "poll-only":
        assert deliver(key, keys.ms)
    if path != "native-only":
        key.poll_guide()
    keys.action.assert_called_once_with()
    keys.ms += 500
    key.poll_guide()
    assert deliver(key, keys.ms)
    keys.action.assert_called_once_with()
    keys.down.clear()
    key.poll_guide()
    keys.ms += 300
    keys.down.add(F6)
    key.poll_guide()
    assert keys.action.call_count == 2


def test_late_native_after_long_hold_and_release_does_not_repeat(keys):
    key = app.HotkeyFilter(keys.action, DRAFT, poll_fallback=True)
    assert key.register("F6")
    keys.ms += 25
    press = keys.ms
    keys.down.add(F6)
    key.poll_guide()
    keys.ms += 700
    keys.down.clear()
    key.poll_guide()
    keys.ms += 500
    assert deliver(key, press)
    keys.action.assert_called_once_with()
    # A quick second tap between polls still reaches the native handler.
    assert deliver(key, keys.ms)
    assert keys.action.call_count == 2


def test_switching_window_or_phase_while_held_requires_a_new_press(keys):
    draft = app.HotkeyFilter(keys.action, DRAFT, poll_fallback=True)
    match = app.HotkeyFilter(keys.action, MATCH, poll_fallback=True)
    assert draft.register("F6")
    keys.ms += 20
    old_press = keys.ms
    keys.down.add(F6)
    draft.unregister()
    keys.ms += 500
    assert draft.register("F6")
    assert deliver(draft, old_press)
    draft.poll_guide()
    draft.unregister()
    assert match.register("F6")
    assert not deliver(match, old_press, ident=DRAFT)
    match.poll_guide()
    keys.ms += 100
    keys.down.clear()
    match.poll_guide()
    keys.action.assert_not_called()
    keys.down.add(F6)
    keys.ms += 500
    match.poll_guide()
    keys.action.assert_called_once_with()


@pytest.mark.parametrize("modifier,mask", [(0x10, 4), (0x11, 2), (0x12, 1), (0x5B, 8), (0x5C, 8)])
def test_releasing_modifier_before_f6_does_not_send(keys, modifier, mask):
    key = app.HotkeyFilter(keys.action, MATCH, poll_fallback=True)
    assert key.register("F6")
    keys.ms += 25
    keys.down.update({modifier, F6})
    key.poll_guide()
    assert not deliver(key, keys.ms, modifiers=mask)
    keys.down.remove(modifier)
    keys.ms += 400
    key.poll_guide()
    keys.action.assert_not_called()


def test_registration_failure_and_unregister_disable_polling(keys):
    key = app.HotkeyFilter(keys.action, MATCH, poll_fallback=True)
    assert key.register("F6")
    keys.user.GetAsyncKeyState.reset_mock()
    key.unregister()
    keys.down.add(F6)
    key.poll_guide()
    keys.user.RegisterHotKey.return_value = False
    assert not key.register("F6")
    key.poll_guide()
    assert not deliver(key, keys.ms)
    keys.user.GetAsyncKeyState.assert_not_called()
    keys.action.assert_not_called()


def test_queued_native_from_previous_registration_rejected_across_clock_wrap(keys):
    keys.ms = 0xfffffff0
    key = app.HotkeyFilter(keys.action, DRAFT, poll_fallback=True)
    assert key.register("F6")
    keys.ms += 50
    assert deliver(key, 0xffffff00)
    keys.action.assert_not_called()
    assert deliver(key, keys.ms)
    keys.ms += 400
    assert deliver(key, keys.ms - 400)
    keys.action.assert_called_once_with()


def test_scoreboard_releases_f6_only_for_a_new_press(keys):
    binding = app.HotkeyFilter(keys.action, MATCH, poll_fallback=True)
    assert binding.register("F6")
    keys.ms += 100
    keys.down.add(9)
    binding.poll_guide()
    keys.ms += 20
    keys.down.add(F6)
    assert deliver(binding, keys.ms)
    keys.ms += 40
    keys.down.remove(9)
    binding.poll_guide()
    keys.ms += 40
    binding.poll_guide()
    assert deliver(binding, keys.ms - 80)
    keys.action.assert_not_called()
    keys.down.clear()
    binding.poll_guide()
    keys.ms += 200
    keys.down.add(F6)
    binding.poll_guide()
    assert deliver(binding, keys.ms)
    keys.action.assert_called_once()


def test_ctrl_f6_requires_the_modifier_for_poll_fallback(keys):
    binding = app.HotkeyFilter(keys.action, MATCH, poll_fallback=True, shortcut="Ctrl+F6")
    assert binding.register("F6")
    keys.ms += 25
    keys.down.add(F6)
    binding.poll_guide()
    assert not keys.action.called
    keys.down.add(0x11)
    keys.ms += 25
    binding.poll_guide()
    keys.action.assert_called_once_with()


@pytest.mark.parametrize("value,expected", [("f6", "F6"), ("ctrl+shift+f8", "Ctrl+Shift+F8")])
def test_hotkey_parser_normalizes_chords(value, expected):
    parsed = app.parse_hotkey(value)
    assert parsed and parsed[0] == expected
