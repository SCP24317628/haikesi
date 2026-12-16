"""Exercise the three AramHex views offline without focusing any desktop window."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scale", ["1", "1.5"])
def test_stats_page(tmp_path, scale):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_stats_page", str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=45,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=scale, PYTHONUTF8="1"))
    assert not result.returncode, result.stderr.decode("utf-8", errors="replace")


if __name__ == "__main__":
    from unittest.mock import patch

    from PySide6.QtCore import Qt
    from haikesi import aramhex
    from haikesi.data import DataStore
    from haikesi.main import _block_network, _qt
    from haikesi.pentakill import SKILL_KEYS
    from haikesi.runtime import resources
    from haikesi.stats_page import StatsPage

    network = _block_network()
    app = _qt()
    errors = []

    def on_error(t, e, tb):
        sys.__excepthook__(t, e, tb)
        errors.append(str(e))

    sys.excepthook = on_error
    store = DataStore(resources() / "tencent", Path(sys.argv[1]) / "cache", client=object())
    page = StatsPage(store)
    page.resize(655, 385)
    page.show()
    app.processEvents()
    assert page.empty.isVisible() and not page.table.isVisible()
    assert "选择" in page.empty.text()

    page.set_hero("115")
    app.processEvents()
    assert "AramHex" in page.source.text() and aramhex.metadata()["stat_date"] in page.source.text()
    assert page.table.isVisible()
    table = page.table
    assert table.rowCount() == len(aramhex.hero_augments("115").keys() - SKILL_KEYS.keys())
    assert not table.horizontalScrollBar().maximum()
    role = Qt.ItemDataRole.UserRole

    def visible_rows():
        return [i for i in range(table.rowCount()) if not table.isRowHidden(i)]

    def values(col):
        return [table.item(i, col).data(role) for i in visible_rows()]

    assert values(4) == sorted(values(4), reverse=True)
    page.search.setText("尤里卡")
    found, = visible_rows()
    assert not table.item(found, 0).icon().isNull()
    row = aramhex.augment_stats("115", "1030")
    assert [table.item(found, i).data(role) for i in range(1, 5)] == [
        row[k] for k in ("win_rate", "wins", "losses", "games")]
    page.search.setText("未收录强化名称")
    assert page.empty.isVisible() and not page.table.isVisible()
    page.search.clear()
    page.hide_small.setChecked(True)
    assert 0 < len(visible_rows()) < table.rowCount()
    for col in range(1, 5):
        table.sortItems(col, Qt.SortOrder.DescendingOrder)
        assert values(col) == sorted(values(col), reverse=True)
        assert not any(values(0))
    page.hide_small.setChecked(False)
    page.show_section("skills")
    text = page.skills.toPlainText()
    assert all(token in text for token in ("弹跳炸弹", "定点爆破", "海克斯爆破雷区", "样本少", "R 单独统计"))
    assert text.index("弹跳炸弹") < text.index("定点爆破") < text.index("海克斯爆破雷区")
    page.show_section("destiny")
    text = page.destiny.toPlainText()
    assert "风暴狂涌" in text and "虚空之杖" in text and "5 分钟" in text
    assert "首件" in page.source.text()
    page.set_hero("432")
    assert "跨版本" in page.destiny.toPlainText() and "AD" in page.destiny.toPlainText()
    page.set_hero("234")
    assert "佛耶戈" in page.destiny.toPlainText() and "风暴狂涌" not in page.destiny.toPlainText()
    page.set_hero("51")
    page.show_section("augments")
    assert table.rowCount() == len(aramhex.hero_augments("51").keys() - SKILL_KEYS.keys())

    for key in ("skills", "destiny"):
        page.show_section(key)
        view = page.tabs.currentWidget()
        for hid in store.heroes():
            page.set_hero(hid)
            app.processEvents()
            assert not view.horizontalScrollBar().maximum(), (key, hid)
            if key == "skills":
                skills = aramhex.pentakill_stats(hid)
                assert view.toPlainText().count("暂无样本") == 4 - len(skills)
            else:
                items = aramhex.destiny_items(hid)
                assert view.toHtml().count("<img ") == len(items)
                for item in items:
                    assert item["name"] in view.toPlainText()
                    assert f"{item['games']:,}" in view.toPlainText()
    with patch.object(aramhex, "metadata", return_value={}):
        page.set_hero("115")
        for key in page.sections:
            page.show_section(key)
            if key == "augments":
                assert not table.rowCount() and page.empty.isVisible()
            else:
                assert "缺少" in page.tabs.currentWidget().toPlainText()
    page.close()
    assert not errors and not network["attempts"]
