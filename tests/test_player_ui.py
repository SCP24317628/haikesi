"""Exercise the player journey using real local data and isolated Qt windows."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scale", ["1", "1.25", "1.5", "2"])
def test_player_journey(scale, tmp_path):
    run = subprocess.run([sys.executable, "-B", "-m", "tests.test_player_ui", str(tmp_path)],
                         cwd=Path(__file__).resolve().parents[1], timeout=40,
                         env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR=scale,
                                  PYTHONUTF8="1"), capture_output=True)
    assert run.returncode == 0, run.stderr.decode("utf-8", errors="replace")


if __name__ == "__main__":
    from unittest.mock import patch
    from haikesi.main import _qt, _block_network
    from haikesi.app import MainWindow, SettingsDialog, read_options, badge_height
    from haikesi.maintenance import MaintenanceDialog
    from haikesi.controller import Controller
    from haikesi.data import DataStore
    from haikesi.runtime import Settings, resources
    from haikesi.game import GameState
    from haikesi.theme import CrystalBanner
    from PySide6.QtCore import QEvent, QObject, Qt, QTimer
    from PySide6.QtGui import QInputMethodEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel, QApplication, QCheckBox, QWidget

    network = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    errors = []
    def record_exception(t, e, tb):
        sys.__excepthook__(t, e, tb)
        errors.append(str(e))

    sys.excepthook = record_exception
    home = Path(sys.argv[1])
    settings = Settings(home)
    store = DataStore(resources() / "tencent", home / "cache")
    class StartupWatcher(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.Show and isinstance(obj, QWidget) and obj.isWindow():
                premature.append(type(obj).__name__)
            return False

    premature = []
    watcher = StartupWatcher()
    app.installEventFilter(watcher)
    with patch("haikesi.app.QSystemTrayIcon.isSystemTrayAvailable", return_value=True):
        initial = MainWindow(store, settings)
        assert not premature, premature
        assert initial.to_tray.window() is initial and not initial.to_tray.isHidden()
        initial.close()
        initial.deleteLater()
    app.removeEventFilter(watcher)
    with (patch("threading.Thread.start"), patch("haikesi.app.HotkeyFilter.register", return_value=True),
          patch("haikesi.app.QSystemTrayIcon.isSystemTrayAvailable", return_value=False),
          patch("haikesi.vision.window.find_game_window", return_value=None)):
        view = MainWindow(store, settings)
        c = Controller(view, store, settings, resources(), home, offline=True)
        c.timer.stop()
        c.show_status()
        view.resize(900, 650)
        view.show()
        app.processEvents()
        assert (view.width(), view.height()) == (900, 650)
        assert view.windowTitle() == app.applicationDisplayName()
        assert view.lobby.isVisible() and not view.squad.isVisible()
        assert view.program_update_button.isHidden()
        view.show_program_update("4.3.8")
        assert view.program_update_button.isVisible()
        assert view.program_update_button.text() == "立即更新  v4.3.8"
        view.hide_program_update()
        assert view.program_update_button.isHidden()
        assert view.tabs.controls[view.tabs.tabText(0)].isChecked()
        banner = view.lobby.findChild(CrystalBanner).grab().toImage()
        assert banner.pixelColor(banner.width() // 3, banner.height() // 7).lightness() < 105
        for tile in view.lobby.heroes + view.lobby.augments:
            assert tile.isVisible() and "选取率" in tile.subtitle.text()
            assert tile.subtitle.sizeHint().width() <= tile.subtitle.width()
        picker = view.hero
        popup = picker.completer().popup()

        def search(query):
            picker.setFocus()
            picker.lineEdit().selectAll()
            if query.isascii():
                QTest.keyClicks(picker.lineEdit(), query)
            else:
                event = QInputMethodEvent()
                event.setCommitString(query)
                app.sendEvent(picker, event)
            app.processEvents()
            assert popup.isVisible() and picker.currentText() == query
            return popup.currentIndex()

        for query, hid, click in (("女警", "51", False), ("青钢影", "164", True), ("nvjing", "51", False),
                                  ("卡密尔", "164", False), ("女枪", "21", True), ("QGY", "164", False)):
            view.tabs.go("图鉴")
            before = c.active_hero
            index = search(query)
            assert popup.selectionModel().isSelected(index)
            assert index.data(Qt.ItemDataRole.UserRole) == hid
            assert c.active_hero == before
            assert index.data(Qt.ItemDataRole.DecorationRole) is not None
            if click:
                QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton,
                                 pos=popup.visualRect(index).center())
            else:
                QTest.keyClick(popup, Qt.Key.Key_Return)
            app.processEvents()
            assert not popup.isVisible()
            assert view.details.isVisible() and c.active_hero == view.hero_id == picker.currentData() == hid
            assert store.heroes()[hid]["nick"] in picker.currentText()
        assert search("刀妹").data(Qt.ItemDataRole.UserRole) == "39"
        QTest.keyClick(popup, Qt.Key.Key_Down)
        QTest.keyClick(popup, Qt.Key.Key_Return)
        assert c.active_hero == "887"
        assert not search("查不到这位").flags() & Qt.ItemFlag.ItemIsEnabled
        QTest.keyClick(popup, Qt.Key.Key_Return)
        assert c.active_hero == "887"
        view.reload_heroes()
        assert picker.currentData() == "887"
        assert search("女警").data(Qt.ItemDataRole.UserRole) == "51"
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        assert c.active_hero == "887"
        view.home_link.click()
        assert view.lobby.isVisible() and not picker.currentText()
        view.pause.click()
        assert c.paused and "暂停" in view.status.text()
        view.pause.click()
        assert not c.paused
        view.update_button.click()
        assert view.download.property("phase") == "offline"
        view.update_status("working", "同步资料", 100)
        c.notice("已记录本局强化")
        assert view.progress_bar.isVisible() and view.download.text() == "同步资料"
        assert view.footer.isVisible() and view.update_button.width() >= view.update_button.sizeHint().width()
        view.update_status("success", "更新完成")
        view.footer.hide()
        view.lobby.augments[0].click()
        assert c.companion.atlas.isVisible()
        assert view.lobby.augments[0].full_name in c.companion.atlas.toPlainText()
        view.tabs.controls[view.tabs.tabText(0)].click()
        view.lobby.heroes[0].click()
        assert view.hero_id == view.lobby.heroes[0].entry
        assert view.details.isVisible() and view.home_link.isVisible()
        for key, btn in view.tabs.controls.items():
            btn.click()
            app.processEvents()
            assert btn.isChecked() and key == view.tabs.tabText(view.tabs.currentIndex())
            assert sum(b.isChecked() for b in view.tabs.controls.values()) == 1
        view.tabs.controls["强化评级"].click()
        view.home_link.click()
        assert view.lobby.isVisible() and view.tabs.controls["强化评级"].isHidden()
        view.tabs.controls["选人"].click()
        draft = c.companion.draft
        for query, hid in (("青钢影", "164"), ("女警", "51"), ("卡密尔", "164"), ("女枪", "21"),
                           ("剪刀妹", "887"), ("刀妹", "39"), ("Caitlyn", "51")):
            draft.search.setText(query)
            assert draft.preview_id == hid and c.active_hero is None
        assert draft.guide.isVisible() and draft.guide.isEnabled()
        draft.guide.click()
        assert view.details.isVisible() and view.hero_id == "51"
        view.manual_link.click()
        assert view.recovery.isVisible()
        view.tabs.setCurrentIndex(0)
        assert view.recovery.isHidden()
        opts = read_options(settings)
        d = SettingsDialog(settings, view)
        d.show()
        app.processEvents()
        before = d.preview.grab().toImage()
        for key in ("size", "opacity", "font"):
            d.sliders[key].setValue(d.sliders[key].minimum())
            assert d.controls[key].value() == d.sliders[key].minimum()
            assert d.preview.grab().toImage() != before
            d.reset_display()
            assert d.preview.grab().toImage() == before
        d.controls["card_anchor"].setCurrentIndex(1)
        assert d.preview.grab().toImage() != before
        d.reset_display()
        assert d.preview.grab().toImage() == before
        d.controls["compact"].click()
        assert d.preview.grab().toImage() != before
        assert badge_height(d.preview.row, d.preview.options) == 54
        assert badge_height({"skill_key": "Q"}, d.preview.options) == 82
        assert "x" not in d.controls and "y" not in d.controls
        d.tabs.setCurrentIndex(d.tabs.indexOf(d.layout_preview.parentWidget()))
        app.processEvents()
        for key in ("shop_align", "shop_size", "tab_side"):
            previous = d.layout_preview.grab().toImage()
            d.controls[key].setCurrentIndex(0 if key == "shop_size" else 1)
            assert d.layout_preview.grab().toImage() != previous
        d.tabs.setCurrentIndex(3)
        app.processEvents()
        labels = [w for w in d.tabs.currentWidget().findChildren(QLabel) if w.isVisible()]
        assert all(w.height() >= w.heightForWidth(w.width()) for w in labels if w.wordWrap())
        options = [w for w in d.tabs.currentWidget().findChildren(QCheckBox) if w.isVisible()]
        shortcuts = " ".join(w.text() for w in labels + options)
        assert all(t in shortcuts for t in ("F6", "F7", "F8", "阵容教练", "按英雄名", "对方排名", "所有人频道 /all"))
        assert "每按一次发一条" in shortcuts and "称号只用文字" in shortcuts
        assert "另显示海斗综合分" not in shortcuts and "发送两行" not in shortcuts
        d.cancel.click()
        assert read_options(settings) == opts

        general = []

        def change_settings():
            d = QApplication.activeModalWidget()
            if not isinstance(d, SettingsDialog):
                errors.append("settings dialog unavailable")
                return
            d.controls["font"].setValue(115)
            assert not hasattr(d, "hotkey")
            d.tabs.setCurrentIndex(d.tabs.indexOf(d.speed.parentWidget()))
            general.extend(w.text() for w in d.tabs.currentWidget().findChildren(QLabel))
            d.save.click()

        QTimer.singleShot(0, change_settings)
        view.show_settings()
        info = " ".join(general)
        assert all(t in info for t in ("按住 Tab", "松开即收起", "P"))
        assert not any(t in info for t in ("F6", "F7", "F8", "Ctrl", "标题小图"))
        assert "hotkey" not in settings.values
        assert not hasattr(view, "hotkey_hint")
        info = c.companion.current.toPlainText()
        assert not any(t in info for t in ("F6", "F7", "F8", "Ctrl", "队聊", "简报"))
        assert read_options(settings)["font"] == c.cards[0].options["font"] == 115
        help_page = MaintenanceDialog(view, store, home, settings, lambda: False, lambda: None)
        help_page.resize(740, 500)
        help_page.show()
        for i in range(3):
            help_page.tabs.setCurrentIndex(i)
            app.processEvents()
            labels = [w for w in help_page.findChildren(QLabel) if w.isVisible()]
            assert not any(term in w.text() for w in labels for term in
                           ("SHA-256", "GitHub", "完整性", "临时目录", "Windows 内部版本", "安装已暂停"))
            assert not help_page._task
        help_page.close()
        state = GameState(True, "ChampSelect", "50", ["50", "51"], "offline", 2400, True, False,
                          home / "mock", bench_ids=["157"])
        c.events.game.emit(state)
        app.processEvents()
        assert draft.isVisible() and not draft.guide.isVisible()
        assert draft.preview.horizontalScrollBar().maximum() == 0
        draft.search.setText("Caitlyn")
        assert draft.preview_id == "51" and c.active_hero == "50"
        c.detail.sync_capture_mask = lambda: None
        c.detail.resize(400, 555)
        c.companion.details()
        c.detail.show()
        app.processEvents()
        assert c.detail.browser.horizontalScrollBar().maximum() == 0
        assert not c.detail.grab().isNull()
        c.shutdown()
        view.close()
        assert not network["attempts"]
    if errors:
        raise RuntimeError(errors)
