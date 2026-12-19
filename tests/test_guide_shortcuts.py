"""Synthetic native messages and key states. No actual desktop input."""
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from haikesi import app
from haikesi.vision import window as win


@pytest.fixture()
def keys(monkeypatch):
    down = set()
    user = Mock()
    user.RegisterHotKey.return_value = True
    user.GetAsyncKeyState.side_effect = lambda key: 0x8000 if key in down else 0
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user, kernel32=SimpleNamespace(GetTickCount=lambda: 1000)), raising=False)
    clock = Mock(return_value=10.0)
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=clock))
    return SimpleNamespace(down=down, user=user, clock=clock)


def deliver(binding, vk=None, modifiers=None):
    msg = wintypes.MSG()
    msg.message = 0x312
    msg.wParam = binding.ident
    msg.lParam = ((vk or binding.vk) << 16) | (binding.modifiers if modifiers is None else modifiers)
    return binding.nativeEventFilter(None, ctypes.addressof(msg))[0]


@pytest.mark.parametrize("key,mod", [
    ("Tab", 0), ("F7", 0), ("F8", 0), ("F9", 0), ("F10", 0), ("F11", 0), ("F12", 0),
    ("G", 2), ("H", 2), ("J", 2), ("T", 2), ("P", 0), ("Esc", 0),
])
def test_only_plain_f6_can_be_registered(keys, key, mod):
    action = Mock()
    binding = app.HotkeyFilter(action, modifiers=mod, poll_fallback=True)
    assert not binding.register(key)
    keys.down.update([9, 0x11, 0x75, 0x76, ord("G"), ord("H"), ord("J")])
    binding.poll_guide()
    assert not deliver(binding)
    keys.user.RegisterHotKey.assert_not_called()
    keys.user.GetAsyncKeyState.assert_not_called()
    action.assert_not_called()


def test_custom_ctrl_f6_can_be_registered(keys):
    action = Mock()
    binding = app.HotkeyFilter(action, poll_fallback=True, shortcut="Ctrl+F6")
    assert binding.register("F6")
    keys.user.RegisterHotKey.assert_called_once_with(None, binding.ident, 0x4002, 0x75)


def test_held_f6_does_not_cross_focus_or_trigger_on_conflict(keys):
    action = Mock()
    binding = app.HotkeyFilter(action, poll_fallback=True)
    keys.down.add(0x75)
    assert binding.register("F6")
    binding.poll_guide()
    keys.user.RegisterHotKey.assert_called_once_with(None, binding.ident, 0x4000, 0x75)
    keys.user.RegisterHotKey.return_value = False
    assert not binding.register("F6")
    assert not deliver(binding)
    binding.poll_guide()
    action.assert_not_called()


def test_foreground_client_takes_precedence_over_hidden_helpers(keys, monkeypatch):
    monkeypatch.setattr(win, "foreground_window", lambda: 42)
    monkeypatch.setattr(win, "_find", lambda cls, name: 11)
    monkeypatch.setattr(win, "client_rect", lambda hwnd: win.Rect(0, 0, 1240, 720))
    keys.user.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", "RCLIENT")
    assert win.find_client_window() == 42
    keys.user.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", "Other")
    assert win.find_client_window() == 11
