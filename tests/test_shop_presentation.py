"""Offline checks for the shared desktop and legacy hero guide."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from haikesi.presentation import hero_html


@pytest.mark.parametrize("source", ["core", "full"])
def test_hero_guide_defers_item_lists_to_shop(source):
    store = Mock()
    store.heroes.return_value = {"1": {"name": "英雄"}, "2": {"name": "搭档"}}
    store.metadata.return_value = {}
    store.augments.return_value = {str(i): {"name": f"优选{i}"} for i in range(1, 4)}
    store.hero_detail.return_value = {
        "augments": [{"id": str(i), "overall_rank": i} for i in range(1, 4)],
        "builds": {key: [{"items": ["123456"]}] for key in (source, "start", "shoes", "other")},
        "unknown_items": ["123456"],
        "skills": [{"max": ["Q", "E", "W"], "win": .45}],
        "partners": [{"hero": "2", "win": .60}],
    }
    page = hero_html(store, "1")
    for text in ("配装方案", "海克斯助手·腾讯101·方案1/2/3", "优选1", "优选2", "优选3",
                 "Q → E → W", "45.00%", "官方搭档参考", "配合胜率 60.00%"):
        assert text in page
    for text in ("123456", "装备", "官方完整组合", "官方核心组合", "出门装", "鞋子", "其他成装", "已生效"):
        assert text not in page
    store.items.assert_not_called()

    store.hero_detail.return_value = {}
    assert "暂无腾讯配装数据" in hero_html(store, "1")
    assert "配装方案" in hero_html(store, None)


def test_shop_guide_at_minimum_window_size():
    # Keep Qt's offscreen platform isolated from the native window capture tests.
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_shop_presentation"],
        cwd=Path(__file__).resolve().parents[1], timeout=30, capture_output=True,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


if __name__ == "__main__":
    from haikesi.app import DetailOverlay, MainWindow
    from haikesi.data import DataStore
    from haikesi.main import _qt
    from haikesi.runtime import resources

    app = _qt()
    snapshot = resources() / "tencent"
    store = DataStore(snapshot, snapshot)
    view = MainWindow(store, {"hotkey": "F12"})
    view.resize(900, 650)
    view.set_hero("50")
    view.shop.setText("按 P 打开商店查看出装参考")
    view.show()
    overlay = DetailOverlay()
    overlay.sync_capture_mask = lambda: None
    overlay.resize(400, 554)
    overlay.browser.setHtml(hero_html(store, "50", pure_mode=True))
    overlay.show()
    app.processEvents()
    assert (view.width(), view.height()) == (900, 650)
    assert view.hotkey_hint.width() >= view.hotkey_hint.sizeHint().width()
    assert all(word in view.hotkey_hint.text() for word in ("按住 Tab", "P"))
    assert not any(word in view.hotkey_hint.text() for word in ("F12", "F7", "F6", "F8", "Ctrl"))
    view.options["report_enabled"] = False
    assert "F6" not in view.shortcut_text() and "按住 Tab" in view.shortcut_text()
    assert view.tabs.tabText(0) == "英雄优选与加点"
    assert view.tabs.tabText(0) in overlay.windowTitle()
    assert all(word in view.data_info.toPlainText() for word in ("AramHex", "ARAMKit", "效果推断"))
    for browser in (view.details, overlay.browser):
        text = browser.toPlainText()
        assert "五杀摇滚" in text and "结算持有胜率" in text and "69,429人次" in text
        assert "助手建议" not in text and "Q ＞ E ＞ W" not in text and "解脱之触" in text
        assert "命运之武器" in text and "首件传说装备" in text and "千变者贾修" in text
        assert "按 P 打开游戏商店" in text and "配装方案" not in text
        assert browser.horizontalScrollBar().maximum() == 0
