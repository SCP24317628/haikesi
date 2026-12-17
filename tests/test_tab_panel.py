"""Physical layout and offline rendering of the passive scoreboard guide."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from haikesi.shop_overlay import shop_rect
from haikesi.tab_panel import TabPanel, panel_rect
from haikesi.vision.window import Rect


def _overlap(a, b):
    return a.left < b.right and b.left < a.right and a.top < b.bottom and b.top < a.bottom


@pytest.mark.parametrize("width,height", [
    (1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160),
    (2560, 1080), (3440, 1440), (5120, 1440),
])
def test_tab_reserved_areas(width, height):
    game = Rect(-width - 80, -150, width, height)
    for content in (264, 557, 608):
        rect = panel_rect(game, content)
        assert rect and rect.left >= game.left + round(.5 * width + .66 * height)
        assert rect.right == game.right - round(12 * height / 1080)
        mirrored = panel_rect(game, content, side="left")
        assert mirrored.left == game.left + round(12 * height / 1080)
        assert mirrored.width == rect.width and mirrored.top == rect.top
        crowded = panel_rect(game, content, side="left", blocked=[mirrored])
        assert not crowded or not _overlap(mirrored, crowded)
        assert rect.top > shop_rect(game).bottom
        assert rect.bottom <= game.bottom - round(.32 * height)
        assert abs(rect.height - content * rect.width / 224) <= .5
        assert 128 <= rect.width <= round(224 * height / 1080)
        shifted = panel_rect(Rect(0, 0, width, height), content)
        assert shifted == Rect(rect.left - game.left, rect.top - game.top, rect.width, rect.height)


@pytest.mark.parametrize("width,height", [(1280, 960), (1280, 1024), (1600, 1000), (1920, 1200)])
def test_narrow_window_reserves_scoreboard_by_height(width, height):
    game = Rect(0, 0, width, height)
    panel = panel_rect(game, 557)
    if width / height < 1.5:
        assert panel is None
    else:
        assert panel and panel.left >= round(width / 2 + .66 * height)


def test_1440p_mayhem_scoreboard_includes_the_right_augment_grid():
    # The item rows end around 2040 but the extra augment column extends past 2180.
    game = Rect(0, 0, 2560, 1440)
    board = Rect(345, 290, 1870, 680)
    for content in (264, 480, 520, 562):
        guide = panel_rect(game, content)
        assert guide and guide.left >= board.right + 15 and guide.width <= 300
        assert guide.right < game.right and guide.bottom <= 980
        assert not _overlap(guide, board)


def test_tab_moves_shrinks_or_hides_without_covering_other_guides():
    game = Rect(0, 0, 1920, 1080)
    normal = Rect(1684, 130, 224, 557)
    assert panel_rect(game, 557) == normal
    shop = Rect(357, 176, 1106, 706)
    destiny = Rect(14, 254, 244, 319)
    assert panel_rect(game, 557, blocked=[shop, destiny]) == normal
    above = Rect(1530, 125, 390, 30)
    below = Rect(1550, 605, 370, 190)
    side = Rect(1850, 185, 70, 433)
    moved = panel_rect(game, 557, blocked=[above])
    assert moved.width == normal.width and moved.top > above.bottom
    for blocks in [[side], [above, below], [side, below, above]]:
        shrunk = panel_rect(game, 557, blocked=blocks)
        assert shrunk and shrunk.width < normal.width
        assert all(not _overlap(shrunk, r) for r in blocks)
    assert panel_rect(game, 557, blocked=[Rect(1490, 300, 430, 215)]) is None
    assert panel_rect(game, 557, blocked=[game]) is None
    assert panel_rect(Rect(0, 0, 800, 450), 557) is None
    assert panel_rect(Rect(0, 0, 0, 0), 557) is None


@pytest.mark.parametrize("dpi", ["1", "1.5", "2"])
def test_tab_panel_offscreen(dpi):
    subprocess.run([sys.executable, "-B", "-m", "tests.test_tab_panel"],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=30,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=dpi))


def _exercise(app, directory):
    from PySide6.QtCore import Qt
    from haikesi.data import DataStore
    from haikesi.runtime import resources

    store = DataStore(resources() / "tencent", directory, client=object())
    game = Rect(-1920, 0, 1920, 1080)
    panel = TabPanel()
    assert panel.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert panel.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert panel.windowFlags() & Qt.WindowType.WindowTransparentForInput
    picks, history = ["3081", "1029"], ["gold", "gold"]

    def render():
        app.processEvents()
        assert panel.isVisible() and panel._presented_rect.left < 0
        pix = panel.grab()
        assert not pix.isNull()
        assert abs(pix.width() / pix.devicePixelRatio() - panel._presented_rect.width) <= .5
        img = pix.toImage()
        assert len({img.pixel(x, y) for x in range(0, img.width(), 8)
                    for y in range(0, img.height(), 8)}) > 50

    with patch("haikesi.tab_panel.synergies", return_value=[
        ("1029", "3086", "这是较长的联动说明，应该折行并且最多仅展示两行。" * 6, "卡莎双选胜率 61.9%"),
        ("1029", "1058", "技能也能触发攻击特效。", "效果推断"),
        ("1029", "2016", "技能命中追加伤害。", "效果推断"),
    ]) as lookup, patch("haikesi.tab_panel.next_odds", return_value=(0., 75., 25.)) as odds:
        panel.present(store, "145", game, picks, history)
        render()
        assert panel._hero.name == "卡莎" and len(panel._best) == 3
        assert panel._anchor == "1029" and panel._odds == (0., 75., 25.)
        assert len(panel._pairs[0][2]) == 2 and panel._pairs[0][2][-1].endswith("…")
        panel.present(store, "145", game, picks, history, blocked=[game])
        assert not panel.isVisible()
        panel.present(store, "145", game, picks, history)
        render()
        lookup.assert_called_once()
        history.extend(["silver", "prismatic"])
        panel.present(store, "145", game, picks, history)
        render()
        assert len(panel._history) == 4 and panel._odds is None
        for missing in (None, ["silver", "?"], [None]):
            panel.present(store, "145", game, picks, missing)
            render()
            assert panel._history is None and panel._odds is None
        odds.assert_called_once()
    with patch("haikesi.tab_panel.synergies", return_value=[]), \
            patch("haikesi.tab_panel.top_augments", return_value=[]), \
            patch.object(store, "icon_path", side_effect=OSError):
        panel.present(store, "51", game, [], None)
        render()
        assert not panel._pairs and not panel._best and not panel._icons
        assert not panel._picks and panel._anchor is None
    panel.present(store, "145", game, picks, ["gold", "gold"])
    render()
    assert panel._odds == (26.1, 41.9, 32.)
    assert panel._anchor == "1029" and any(b == "3086" for a, b, *_ in panel._pairs)
    panel.present(store, "145", game, [], [])
    render()
    assert not panel._picks and panel._history == () and panel._odds is None
    panel.present(store, None, game, [], None)
    assert not panel.isVisible()
    panel.close()


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt

    guard = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    with TemporaryDirectory() as temp:
        _exercise(app, Path(temp))
    assert not guard["attempts"]
