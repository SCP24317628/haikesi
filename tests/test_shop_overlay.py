"""Shop strip checks use real Tencent snapshots and never open an interactive window."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from haikesi.data import DataStore
from haikesi.match_plan import canonical
from haikesi.runtime import resources
from haikesi.shop_advice import ShopAdvisor
from haikesi.shop_overlay import ShopOverlay, shop_guide, shop_rect
from haikesi.vision import window as win


UPGRADES = [
    ("3004", "魔宗", "3042", "魔切"),
    ("3003", "大天使之杖", "3040", "炽天使之拥"),
    ("2526", "耳语头环", "2530", "歌之权冠"),
    ("3119", "凛冬之临", "3121", "末日寒冬"),
]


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
        "start": [{"items": ["2003", "2003"]}], "core": [{"items": ["999991", "999992"]}],
    }}
    store.items.return_value = {"2003": {"name": "生命药水"}}
    guide = shop_guide(store, "51")
    assert guide.start[0].name == "生命药水×2"
    assert guide.sets[0][0] == "—"
    assert [i.name for i in guide.sets[0][1]] == ["ID 999991", "ID 999992"]
    store.icon_path.assert_not_called()
    assert shop_guide(store, "0") is None
    store.hero_detail.return_value = {}
    assert shop_guide(store, "51") is None


@pytest.mark.parametrize("base,base_name,upgrade,name", UPGRADES)
def test_tear_upgrades_have_distinct_icons_and_share_one_purchase(base, base_name, upgrade, name):
    root = resources() / "tencent"
    store = DataStore(root, root, client=object())
    items = store.items()
    referenced = store.referenced_icons()
    for iid, expected in ((base, base_name), (upgrade, name)):
        entry = items[iid]
        assert entry["id"] == iid and entry["name"] == expected
        assert entry["icon"].endswith(f"/item/{iid}.png")
        assert entry["icon"] in referenced and store.icon_path(entry["icon"]) is not None
    assert canonical(upgrade) == canonical(base) == base
    with patch.object(store, "hero_detail", return_value={"builds": {"full": [
            {"items": [upgrade, "3158"]}, {"items": [base, "3158"]}]}}):
        guide = shop_guide(store, "81")
        assert [row[0].name for _, row in guide.sets] == [name, base_name]
        advisor = ShopAdvisor(store, "81", guide)
        for owned in (base, upgrade):
            advice = advisor.advise({"items": [owned], "gold": 4000}, [])
            assert base in advice.owned and advice.target not in (base, upgrade)


def test_tear_upgrades_never_overwrite_a_new_official_entry_or_modify_snapshot(tmp_path):
    store = DataStore(tmp_path, tmp_path, client=object())
    assert not store.items()
    original = {"3004": {"name": "魔宗"}, "3042": {"name": "更新后的装备", "icon": "new"}}
    store._loaded["items"] = {"data": original}
    assert store.items()["3042"] == original["3042"]
    del original["3042"]
    assert store.items()["3042"]["name"] == "魔切"
    assert "3042" not in original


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
        pure = ShopOverlay(pure_mode=True)
        pure.present(store, "40", game)
        assert pure.isVisible() and not pure.grab().isNull()
        assert [row[0].name for _, row in pure._guide.sets] == ["歌之权冠"] * 3
        assert all(item.icon in pure._icons for _, row in pure._guide.sets for item in row)
        builds = {"full": [{"items": [iid for _, _, iid, _ in UPGRADES]},
                            {"items": [iid for iid, _, _, _ in UPGRADES]}]}
        with patch.object(store, "hero_detail", return_value={"builds": builds}):
            pure.present(store, "81", game)
            assert pure.isVisible() and not pure.grab().isNull()
            assert all(not pure._icons[item.icon].isNull() for _, row in pure._guide.sets for item in row)
        pure.hide()
    assert not network["attempts"]
