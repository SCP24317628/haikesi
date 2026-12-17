"""Render only the app's shop widgets in isolated, offline Qt subprocesses."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest


@pytest.mark.parametrize("case", ["selection", "geometry", "lifecycle"])
def test_destiny_shop_offscreen(case):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_shop_destiny_list", case],
        cwd=Path(__file__).resolve().parents[1], timeout=35, capture_output=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1", PYTHONUTF8="1"),
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def _pixels(widget):
    from PySide6.QtGui import QImage

    assert widget.isVisible() and widget.width() > 0 and widget.height() > 0
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    widget.render(image)
    # Avoid treating two equally blank renders as identical recommendations.
    samples = {image.pixel(x, y) for x in range(0, image.width(), 7) for y in range(0, image.height(), 5)}
    assert len(samples) > 10 and any(pixel >> 24 > 180 for pixel in samples)
    return image


def _passive(widget):
    from PySide6.QtCore import Qt

    assert widget.isWindow() and widget.focusPolicy() == Qt.FocusPolicy.NoFocus
    for flag in (Qt.WindowType.WindowTransparentForInput, Qt.WindowType.WindowDoesNotAcceptFocus,
                 Qt.WindowType.FramelessWindowHint, Qt.WindowType.WindowStaysOnTopHint):
        assert widget.windowFlags() & flag
    for attr in (Qt.WidgetAttribute.WA_TranslucentBackground, Qt.WidgetAttribute.WA_ShowWithoutActivating,
                 Qt.WidgetAttribute.WA_TransparentForMouseEvents):
        assert widget.testAttribute(attr)


def _exercise(app, store, case, masks):
    from haikesi.aramhex import destiny_items
    from haikesi.live import parse_live
    from haikesi.shop_overlay import ShopOverlay, shop_rect
    from haikesi.vision.window import Rect

    shop = ShopOverlay(pure_mode=True)
    game = Rect(0, 0, 1920, 1080)

    def hidden():
        app.processEvents()
        assert shop.destiny_list is None or not shop.destiny_list.isVisible()
        assert not masks.get("shop-destiny")

    def visible(hero, bounds):
        app.processEvents()
        side = shop.destiny_list
        assert shop.isVisible() and side is not None and side is not shop and side.isVisible()
        _passive(side)
        top, panel = shop._presented_rect, side._presented_rect
        assert top == shop_rect(bounds) and masks["shop"] == [top]
        assert isinstance(panel, Rect) and masks["shop-destiny"] == [panel]
        assert bounds.left <= panel.left < panel.right <= bounds.left + bounds.width // 2
        assert bounds.top <= panel.top < panel.bottom <= bounds.bottom
        assert not shop.geometry().intersects(side.geometry())
        assert side.geometry().getRect() == (panel.left, panel.top, panel.width, panel.height)
        assert side.hero == shop._guide.hero.name and side.rows == shop._destiny
        assert [(item.id, item.name, row["games"]) for item, row in side.rows] == [
            (row["item"], row["name"], row["games"]) for row in destiny_items(hero)]
        _pixels(side)

    if case == "selection":
        _passive(shop)
        for hero, count in (("51", 1), ("115", 2), ("145", 3), ("432", 3), ("234", 0)):
            shop.set_context()
            shop.present(store, hero, game)
            hidden()
            guide, before = shop._guide, _pixels(shop)
            assert guide.hero.id == hero and guide.sets and shop._destiny is None
            shop.set_context(selected=["3081"])
            app.processEvents()
            assert len(shop._destiny) == count
            if count:
                visible(hero, game)
            else:
                hidden()
            assert shop._guide == guide and shop._presented_rect == shop_rect(game)
            assert _pixels(shop) == before, f"Destiny replaced the regular shop strip for {hero}"
            shop.hide()
            hidden()
            shop.present(store, hero, game)
            if count:
                visible(hero, game)
            else:
                hidden()
            assert _pixels(shop) == before, f"Reopening P replaced the regular shop strip for {hero}"
            shop.set_context(selected=[])
            hidden()
            assert shop._destiny is None and _pixels(shop) == before
    elif case == "geometry":
        shop.set_context(inferred=True)
        for width, height in ((900, 650), (1280, 720), (1366, 768), (1600, 900),
                              (1920, 1080), (2560, 1440), (3440, 1440), (3840, 2160)):
            for x, y in ((0, 0), (-width - 80, -height // 2)):
                bounds = Rect(x, y, width, height)
                shop.present(store, "145", bounds)
                visible("145", bounds)
        shop.set_context(inferred=False)
        hidden()
        shop.set_context(selected=["3081"])
        for top in (152, 70, 40, 30, 0, 152):
            shop.shop_bounds = Rect(110, top, 1250, 812)
            shop.present(store, "145", game)
            side = shop.destiny_list
            _pixels(side)
            assert side._presented_rect.left > shop.shop_bounds.right
            if top >= 40:
                _pixels(shop)
                assert shop._icons_only == (top < 152)
                assert shop._presented_rect.bottom < top
            else:
                assert not shop.isVisible()
            if not top:
                shop.hide()
                hidden()
    else:
        # An offer seen in the live snapshot is not a selected augment.
        data = {"activePlayer": {"riotId": "local#1", "augmentChoices": [3081, 1344, 1388]},
                "allPlayers": [{"riotId": "local#1", "team": "ORDER", "championId": 115, "items": []}]}
        live = parse_live(data, "115", store)
        assert live.get("allies") == [] and not live["augments"]
        shop.set_context(live, selected=["1344"])
        shop.present(store, "115", game)
        hidden()
        assert shop.isVisible() and shop._destiny is None
        data["activePlayer"]["selectedAugmentIds"] = [3081]
        shop.set_context(parse_live(data, "115", store))
        visible("115", game)
        for _ in range(4):
            shop.hide()
            hidden()
            assert not masks.get("shop")
            shop.present(store, "115", game)
            visible("115", game)
        shop.present(store, "234", game)
        hidden()
        assert shop.isVisible() and shop._guide.hero.id == "234" and shop._destiny == []
        shop.present(store, "51", game)
        visible("51", game)
        shop.present(store, "", game)
        hidden()
        assert not shop.isVisible() and not masks.get("shop")
        hint = ShopOverlay(pure_mode=True, hint=True)
        hint.set_context(selected=["3081"])
        hint.present(store, "115", game)
        app.processEvents()
        assert hint.isVisible() and masks["destiny"] == [hint._presented_rect]
        assert not masks.get("shop-destiny") and not masks.get("shop")
        assert not getattr(hint, "destiny_list", None) or not hint.destiny_list.isVisible()
        _passive(hint)
        _pixels(hint)
        hint.hide()
        app.processEvents()
        assert not masks.get("destiny")
    shop.hide()
    hidden()
    assert not masks.get("shop")


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt

    network = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    from haikesi.data import DataStore
    from haikesi.runtime import resources
    from haikesi.vision import window as win

    masks = {}
    with TemporaryDirectory() as directory, patch.object(win, "set_drawn", masks.__setitem__), \
            patch.object(win, "set_window_rect"), patch.object(win, "place_guide"):
        store = DataStore(resources() / "tencent", Path(directory), client=object())
        _exercise(app, store, sys.argv[1], masks)
    assert not network["attempts"]
