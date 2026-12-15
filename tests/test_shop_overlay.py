"""Shop strip checks use real Tencent snapshots and never open an interactive window."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from haikesi.shop_overlay import ShopOverlay, shop_guide, shop_rect
from haikesi.vision import window as win


@pytest.mark.parametrize("width,height", [(900, 650), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)])
def test_shop_rect_stays_centered_in_top_strip(width, height):
    game = win.Rect(-width - 80, -height // 2, width, height)
    rect = shop_rect(game)
    assert game.left < rect.left < rect.right < game.right
    assert abs((rect.left - game.left) - (game.right - rect.right)) <= 1
    assert game.top < rect.top < rect.bottom <= game.top + height * .13
    assert shop_rect(win.Rect(0, 0, 0, 0)) is None


def test_guide_preserves_unknown_ids_counts_and_missing_rates_without_fetching():
    store = Mock()
    store.heroes.return_value = {"51": {"alias": "Caitlyn", "name": "凯特琳"}}
    store.hero_detail.return_value = {"builds": {
        "start": [{"items": ["2003", "2003"]}], "core": [{"items": ["2530", "3121"]}],
    }}
    store.items.return_value = {"2003": {"name": "生命药水"}}
    guide = shop_guide(store, "51")
    assert guide.start[0].name == "生命药水×2"
    assert guide.sets[0][0] == "—"
    assert [i.name for i in guide.sets[0][1]] == ["ID 2530", "ID 3121"]
    store.icon_path.assert_not_called()
    assert shop_guide(store, "0") is None
    store.hero_detail.return_value = {}
    assert shop_guide(store, "51") is None


def test_shop_strip_offscreen():
    # Isolate QApplication so the other tests can select the native Qt platform.
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_shop_overlay"],
        cwd=Path(__file__).resolve().parents[1], timeout=30, capture_output=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1", PYTHONUTF8="1"),
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


if __name__ == "__main__":
    from PySide6.QtCore import Qt
    from haikesi.main import _block_network, _qt
    from haikesi.data import DataStore
    from haikesi.runtime import resources

    network = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    root = resources() / "tencent"
    store = DataStore(root, root)
    overlay = ShopOverlay()
    game = win.Rect(-2560, 0, 2560, 1440)
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert overlay.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    with patch.object(win, "set_drawn") as mask:
        overlay.present(store, "51", game)
        app.processEvents()
        assert overlay.isVisible()
        mask.assert_called_once_with("shop", [shop_rect(game)])
        guide = overlay._guide
        assert guide.hero.name == "凯特琳"
        assert all(len(row) == 6 for _, row in guide.sets) and len(guide.sets) == 3
        if store.metadata("hero_51")["stat_date"] == "2026-12-14":
            assert [item.name for item in guide.start] == ["长剑", "守护者之刃"]
            assert [rate for rate, _ in guide.sets] == ["45.94%", "48.91%", "53.94%"]
            assert guide.sets[0][1][2].name == "多米尼克领主的致意"
            assert len(overlay._icons) == 13
        picture = overlay.grab().toImage()
        assert (picture.width(), picture.height()) == (1680, 136)
        assert picture.pixelColor(0, 0).alpha() == 0
        assert picture.pixelColor(600, 20).alpha() > 200
        with patch.object(overlay, "update") as repaint, patch.object(store, "hero_detail") as detail:
            for _ in range(50):
                overlay.present(store, "51", game)
            repaint.assert_not_called()
            detail.assert_not_called()
            assert mask.call_count == 1
            game = win.Rect(0, -720, 1280, 720)
            overlay.present(store, "51", game)
            app.processEvents()
            assert overlay.width() == shop_rect(game).width
            detail.assert_not_called()
        overlay.hide()
        mask.assert_called_with("shop", [])
        with patch.object(store, "icon_path", return_value=None):
            overlay.present(store, "50", game)
            app.processEvents()
            assert overlay.isVisible() and overlay._guide.hero.name == "斯维因"
            assert not overlay._icons and not overlay.grab().isNull()
        overlay.present(store, "", game)
        assert not overlay.isVisible()
    assert not network["attempts"]
