"""Private, read-only report preview using synthetic selections in offscreen Qt."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock


def test_draft_detail_offscreen():
    subprocess.run([sys.executable, "-B", "-m", "tests.test_draft_detail"],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=30,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1"))


def _exercise(app, directory):
    from PySide6.QtCore import Qt
    from haikesi.data import DataStore
    from haikesi.draft import DraftPanel
    from haikesi.draft_chat import format_report
    from haikesi.draft_stats import Stats
    from haikesi.game import DraftSeat, GameState
    from haikesi.runtime import resources

    store = DataStore(resources() / "tencent", directory, client=object())
    panel = DraftPanel(store, pure_mode=True)
    send = Mock()
    panel.report_requested.connect(send)
    panel.resize(936, 640)
    panel.show()
    button, detail = panel.report_detail_button, panel.report_detail

    def cleared():
        assert panel.report_bar.isHidden() and panel.report_button.isHidden()
        assert button.isHidden() and not button.isChecked()
        assert detail.isHidden() and not detail.toPlainText()

    panel.set_report_detail("no current team")
    cleared()
    team = ["51", "164", "115", "21", "36"]
    seats = tuple(DraftSeat(i, hero, f"synthetic-{i}") for i, hero in enumerate(team))
    state = GameState(connected=True, phase="ChampSelect", is_hex=True, game_id="100",
                      queue_id=2400, draft_room="room", draft_seats=seats,
                      team_ids=team, hero_id=team[0], bench_ids=["22", "157"])
    rows = [Stats(50, 30-i, 3.2, 3000-100*i, {hero: (3, 5)}) for i, hero in enumerate(team)]
    report = format_report(state, rows, store, 50)
    panel.refresh(state)
    cleared()
    panel.report_feedback("正在查询…", busy=True)
    assert not panel._feedback_timer.isActive() and panel.report_bar.isVisible()
    panel.report_feedback("已完成")
    assert panel._feedback_timer.isActive() and panel.report_button.isHidden()
    panel._feedback_timer.timeout.emit()
    cleared()
    panel.search.setText("Ashe")
    panel.search.setFocus()
    app.processEvents()
    preview = panel.preview.toPlainText()
    assert panel.preview_id == "22" and panel.search.hasFocus()
    panel.set_report_detail(report)
    assert button.isVisible() and button.text() == "查看战绩" and detail.isHidden()
    assert panel.report_button.isHidden() and not panel.report_status.text()
    assert not panel.report_button.text() and not panel.report_button.toolTip()
    button.click()
    app.processEvents()
    assert button.text() == "收起战绩" and detail.isVisible()
    panel.report_feedback("已完成")
    panel._feedback_timer.timeout.emit()
    assert not panel.report_status.text() and button.isVisible() and detail.isVisible()
    assert detail.isReadOnly() and detail.toPlainText() == report
    assert detail.textInteractionFlags() == Qt.TextInteractionFlag.NoTextInteraction
    assert detail.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
    assert not detail.openLinks() and not detail.openExternalLinks()
    assert detail.focusPolicy() == button.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert panel.search.hasFocus() and panel.preview.toPlainText() == preview
    assert not panel.grab().isNull() and not detail.geometry().intersects(panel.preview.geometry())
    panel.refresh(replace(state, bench_ids=["22", "157", "523"]))
    assert detail.isVisible() and detail.toPlainText() == report
    panel.resize(565, 318)
    app.processEvents()
    bar = detail.verticalScrollBar()
    assert bar.maximum() > 0 and panel.preview.isVisible()
    bar.setValue(bar.maximum())
    assert bar.value() == bar.maximum() and not panel.grab().isNull()
    button.click()
    assert detail.isHidden() and button.text() == "查看战绩"
    assert panel.preview_id == "22" and panel.search.text() == "Ashe"
    panel.set_report_detail("<b>纯文本</b>")
    assert detail.toPlainText() == "<b>纯文本</b>" and detail.isHidden()
    panel.set_report_detail("")
    cleared()
    for changed in (None, GameState(), replace(state, phase="GameStart"),
                    replace(state, connected=False), replace(state, hero_id="22"),
                    replace(state, team_ids=team[::-1]), replace(state, game_id="200"),
                    replace(state, draft_room="new"), replace(state, draft_room=""),
                    replace(state, draft_seats=seats[:-1]), replace(state, draft_seats=seats[::-1]),
                    replace(state, draft_seats=seats[:-1] + (replace(seats[-1], puuid="other"),)),
                    replace(state, draft_seats=seats[:-1] + (replace(seats[-1], hero="40"),))):
        panel.refresh(state)
        panel.set_report_detail(report)
        button.click()
        assert detail.isVisible()
        panel.refresh(changed)
        cleared()
    solo = replace(state, queue_id=3270, custom_game=True, draft_seats=seats[:1], team_ids=team[:1])
    panel.refresh(solo)
    panel.set_report_detail(format_report(solo, rows[:1], store, 50))
    button.click()
    assert detail.isVisible() and "凯特琳" in detail.toPlainText()
    panel.configure_report(True, True, 100)
    cleared()
    panel.configure_report(False, True, 50)
    panel.set_report_detail("ignored while disabled")
    cleared()
    send.assert_not_called()
    panel.close()


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt

    guard = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    with TemporaryDirectory() as temp:
        _exercise(app, Path(temp))
    assert not guard["attempts"]
