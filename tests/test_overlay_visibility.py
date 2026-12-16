"""Inspect our own native tool windows without displaying them or capturing a desktop."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display affinity")
def test_native_guides_allow_desktop_sharing():
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_overlay_visibility"],
        cwd=Path(__file__).resolve().parents[1], timeout=40, capture_output=True,
        env=dict(os.environ, QT_QPA_PLATFORM="windows", PYTHONUTF8="1"))
    assert result.returncode == 0, (result.stdout + result.stderr).decode("utf-8", errors="replace")


def _exercise(app, store):
    from PySide6.QtCore import Qt
    from haikesi.app import CardOverlay
    from haikesi.shop_overlay import ShopOverlay
    from haikesi.tab_panel import TabPanel
    from haikesi.vision import window as win

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_affinity = user32.GetWindowDisplayAffinity
    get_affinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    get_affinity.restype = wintypes.BOOL
    game = win.Rect(-18000, -17500, 2560, 1440)
    cards = [CardOverlay(i) for i in range(4)]
    shop = ShopOverlay(pure_mode=True)
    hint = ShopOverlay(pure_mode=True, hint=True)
    panel = TabPanel()
    windows = [*cards, shop, shop.destiny_list, hint, panel]
    for window in windows:
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    shop.set_context(selected=["3081"])
    hint.set_context(selected=["3081"])

    def present():
        for i, card in enumerate(cards):
            x = game.left + 400 + i * 500
            card.present({"tier": "S", "rank": i + 1, "hero_name": "卡莎"},
                         (x, game.top + 560, x + 300, game.top + 610), game)
        shop.present(store, "145", game)
        hint.present(store, "145", game)
        panel.present(store, "145", game, ["3081"], ["gold"])
        app.processEvents()

    with patch.object(win, "place_guide", wraps=win.place_guide) as place:
        for cycle in (1, 2):
            present()
            assert shop._guide.sets and shop.destiny_list.rows and hint._destiny and panel._best
            for window in windows:
                hwnd = wintypes.HWND(int(window.winId()))
                value = wintypes.DWORD(0xffffffff)
                assert window.isVisible() and not user32.IsWindowVisible(hwnd)
                assert get_affinity(hwnd, ctypes.byref(value)), ctypes.WinError(ctypes.get_last_error())
                assert value.value == 0, (window.windowTitle(), hex(value.value))
                assert win.window_rect(hwnd.value) == window._presented_rect
                # WS_EX_TOPMOST | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
                flags = user32.GetWindowLongW(hwnd, -20)
                assert flags & 0x08000028 == 0x08000028, (window.windowTitle(), hex(flags))
                print(cycle, window.windowTitle(), hex(value.value), hex(flags))
            present()
            assert place.call_count == cycle * len(windows)
            for window in windows:
                window.hide()
            app.processEvents()


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt
    from haikesi.runtime import resources
    from haikesi.data import DataStore

    guard = _block_network()
    application = _qt()
    assert application.platformName() == "windows"
    with TemporaryDirectory() as directory:
        _exercise(application, DataStore(resources() / "tencent", Path(directory), client=object()))
    assert not guard["attempts"]
