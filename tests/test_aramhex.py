"""Pinned CN normal statistics and pure-shop paths. No game or network required."""
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QApplication

from haikesi import aramhex
from haikesi.app import MainWindow
from haikesi.controller import Controller
from haikesi.data import DataStore
from haikesi.game import GameState
from haikesi.runtime import resources, Settings
from haikesi.vision.window import Rect


def test_aramhex_all_records_and_exceptions(tmp_path):
    s = DataStore(resources() / "tencent", tmp_path / "cache", client=object())
    heroes = s.heroes()
    assert len(heroes) == 173
    meta = aramhex.metadata()
    assert (meta["seq"], meta["patch"], meta["stat_date"], meta["license"]) == (27, "16.24", "2026-12-13", "CC BY-NC 4.0")
    assert meta["matches"] == 15664661
    totals = [0] * 4
    for h in heroes:
        augments = aramhex.hero_augments(h)
        skills = aramhex.pentakill_stats(h)
        destiny = aramhex.destiny_items(h)
        assert augments and 0 < len(skills) <= 4
        assert (not destiny) == (h == "234")
        assert len(destiny) <= 3
        for k, v in skills.items():
            aid = {"Q": "3170", "W": "3171", "E": "3172", "R": "3173"}[k]
            assert v["games"] == augments[aid]["games"] and v["name"] == aramhex.augment_name(aid)
        for v in destiny:
            assert v["item"] in s.items() and v["name"]
            assert v["pooled"] is (h in {"432","267","497"})
        for row in [*augments.values(), *destiny]:
            assert row["wins"] + row["losses"] == row["games"] > 0
            assert row["win_rate"] == row["wins"] / row["games"]
            assert row["low_sample"] is (row["games"] < 3000)
        totals[0] += len(augments)
        totals[1] += len(skills)
        totals[2] += len(destiny)
        totals[3] += sum(row["low_sample"] for row in augments.values())
    assert totals == [24596, 687, 303, 5204]
    q = aramhex.pentakill_stats("115")["Q"]
    assert (q["games"],q["wins"],q["losses"]) == (76894,38942,37952)
    assert aramhex.augment_stats(115, 1030)["wins"] == 97019
    assert aramhex.augment_stats(115, 1337) is None
    assert aramhex.augment_stats(None, "1045") is None
    assert aramhex.destiny_items("145")[0]["style"] == "AD"


def test_missing_and_tampered_stats(tmp_path, monkeypatch):
    monkeypatch.setattr(aramhex, "resources", lambda: tmp_path)
    folder = tmp_path / "aramhex"
    folder.mkdir()
    try:
        for raw in (None, b"{}", b'{"stats": {"115": {"1030": [123,120]}}}'):
            if raw:
                (folder / "snapshot.json").write_bytes(raw)
            aramhex.clear_cache()
            assert not aramhex.metadata() and not aramhex.destiny_items("115")
            assert aramhex.augment_stats("115", "1030") is None
    finally:
        aramhex.clear_cache()


def test_confirmed_destiny_and_pure_profile(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("threading.Thread.start", lambda *_: None)
    monkeypatch.setattr("haikesi.app.HotkeyFilter.register", lambda *_: True)
    monkeypatch.setattr("haikesi.app.QSystemTrayIcon.isSystemTrayAvailable", lambda: False)
    monkeypatch.setattr("haikesi.vision.window.find_game_window", lambda: None)
    store = DataStore(resources() / "tencent", tmp_path / "cache", client=object())
    settings = Settings(tmp_path)
    view = MainWindow(store, settings)
    c = Controller(view, store, settings, resources(), tmp_path, offline=True, pure_mode=True)
    c.timer.stop()
    try:
        p = c.companion
        shop = c.shop_overlay
        shop.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        monkeypatch.setattr("haikesi.vision.window.set_window_rect", lambda *_: None)
        assert c.build_writer is None and p.strategy is None and p.pref.count() == 2
        c.events.game.emit(GameState(True, "InProgress", "115", ["115"], "1234", 2400,
                                     True, True, Path("dummy")))
        p.record_choices("115", ["3081", "1045", "1030"])
        assert not p.j.picks and not shop._selected
        p.action(QUrl("local:add/3081"))
        assert shop._selected == ["3081"] and "下一件" not in p.current.toPlainText()
        rect = Rect(0, 0, 1920, 1080)
        for hid in ["115", "267", "234", "145"]:
            shop.present(store, hid, rect)
            app.processEvents()
            assert not shop._advisor and shop._advice is None and not shop.grab().isNull()
            assert [i.id for i, row in shop._destiny] == [v["item"] for v in aramhex.destiny_items(hid)]
        p.action(QUrl("local:remove/3081"))
        assert shop._destiny is None
        shop.hide()
        p.take((p.request, {"augments":["3081"]}))
        shop.present(store, "115", rect)
        assert len(shop._destiny) == 2 and shop._destiny[0][0].name == "风暴狂涌"
        c.events.game.emit(GameState(True, "EndOfGame"))
        assert shop._destiny is None and not p.j.picks
        assert not (tmp_path / "builds").exists()
    finally:
        c.shutdown()
        view.close()
        app.processEvents()
