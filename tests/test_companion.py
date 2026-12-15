"""Offline user journeys. Synthetic game and GUI state only."""
import json
from pathlib import Path
import zipfile

import numpy as np
import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from haikesi.app import MainWindow, SettingsDialog, read_options
from haikesi.controller import Controller, present_offer
from haikesi.data import DataStore
from haikesi.feedback import save_titles
from haikesi.game import GameState
from haikesi.runtime import Settings, resources
from haikesi.vision.detector import Offer
from haikesi.vision.window import Rect


@pytest.fixture()
def control(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr("threading.Thread.start", lambda *_: None)
    monkeypatch.setattr("haikesi.app.HotkeyFilter.register", lambda *_: True)
    monkeypatch.setattr("haikesi.app.QSystemTrayIcon.isSystemTrayAvailable", lambda: False)
    monkeypatch.setattr("haikesi.vision.window.find_game_window", lambda: None)
    store = DataStore(resources() / "tencent", tmp_path / "cache")
    settings = Settings(tmp_path)
    view = MainWindow(store, settings)
    c = Controller(view, store, settings, resources(), tmp_path, offline=True)
    c.timer.stop()
    try:
        yield c
    finally:
        c.shutdown()
        view.close()
        app.processEvents()


def test_round_and_review(control):
    c = control
    p = c.companion
    state = GameState(True, "ChampSelect", "51", ["51", "99"], "12", 2400, True, False,
                      Path("FakeGame"), bench_ids=["50", "22"])
    c.events.game.emit(state)
    assert p.tabs.currentWidget() is p.draft
    state.phase, state.in_game = "InProgress", True
    c.events.game.emit(state)
    assert p.j.played and p.j.hero == "51"
    ids = ["1004", "1045", "1092"]
    p.advise(c.store.recommend("51", ids), "51", ids)
    assert not p.j.picks and p.j.last_choices == ids
    p.action(QUrl("local:add/1045"))
    p.action(QUrl("local:add/1092"))
    assert p.context("51")[1] == ["1045", "1092"]
    p.details()
    assert "灼烧暴击流" in c.detail.browser.toPlainText()
    p.action(QUrl("local:remove/1045"))
    assert p.context("51")[1] == ["1092"]
    p.field.setCurrentText("炼狱导管")
    p.add.click()
    assert p.j.picks == ["1092", "1045"]
    p.take((p.request, {"gold": 123, "items": ["3089"], "result": "win"}))
    assert p.context("51")[0]["gold"] == 123
    assert not p.context("22")[0]
    c.events.game.emit(GameState(True, "EndOfGame"))
    assert len(p.j.history) == 1 and not p.j.picks
    assert "胜利" in p.past.toPlainText() and "灼烧暴击流" in p.past.toPlainText()
    p.action(QUrl("local:undo/0"))
    assert "待确认" in p.past.toPlainText()
    p.action(QUrl("local:loss/0"))
    p.scope.setCurrentIndex(2)
    assert "0/1 胜" in p.past.toPlainText()


def test_old_snapshot_cannot_contaminate_next_match(control):
    c = control
    p = c.companion
    for match in ("1", "2"):
        c.events.game.emit(GameState(True, "InProgress", "51", ["51"], match, 2400, True, True))
        if match == "1":
            token = p.request
    p.take((token, {"items": ["3089"], "augments": ["1045"], "result": "win"}))
    assert not p.j.items and not p.j.picks and not p.j.result
    assert not p.context("51")[0]


def test_atlas_preference_and_settings(control):
    c = control
    p = c.companion
    p.action(QUrl("local:view/1045"))
    p.pref.setCurrentIndex(p.pref.findData("block"))
    p.preference()
    assert p.j.preferences == {"1045": "block"}
    p.action(QUrl("local:all/"))
    assert "屏蔽首选" in p.atlas.toPlainText()
    settings = SettingsDialog(c.settings, c.view)
    settings.controls["compact"].setChecked(True)
    settings.controls["x"].setValue(-45)
    settings.speed.setCurrentIndex(0)
    settings.accept()
    c.view.options = read_options(c.settings)
    c.apply_settings()
    assert c.cards[0].options["x"] == -45 and c.cards[0].options["compact"]
    assert c.vision.interval == .16
    c.toggle_overlays()
    assert c.overlays_hidden and c.vision.context is None
    c.toggle_overlays()
    assert not c.overlays_hidden


def offer():
    return Offer(["1041", "1045", None], ["A", "B", "private"], [100, 100, 0],
                 [(x, 415, x+310, 465) for x in (433, 805, 1175)], timed_out=(False, False, True))


def test_title_feedback_is_cropped_and_redacted(tmp_path):
    frame = np.zeros((1080, 1920, 3), np.uint8)
    group = offer()
    assert save_titles(tmp_path, frame, (0, 0), group)
    with zipfile.ZipFile(next(tmp_path.rglob("*.zip"))) as archive:
        assert len(archive.namelist()) == 4
        assert json.loads(archive.read("result.json"))["ids"] == ["1041", "1045", None]
        assert b"private" not in archive.read("result.json")
        for i in range(1, 4):
            import cv2
            image = cv2.imdecode(np.frombuffer(archive.read(f"title-{i}.png"), np.uint8), 1)
            assert image.shape == (50, 310, 3)
    group.boxes[0] = (0, 0, 1920, 1080)
    assert not save_titles(tmp_path, frame, (0, 0), group)
    assert not save_titles(tmp_path, frame, (0, 0), None)


def test_timeout_hint_is_not_an_old_score(control, monkeypatch):
    c = control
    captured = {}
    for i, card in enumerate(c.cards):
        monkeypatch.setattr(card, "present", lambda row, *_, i=i: captured.update({i: row}))
    present_offer(c.cards, c.store, "51", offer(), (), Rect(0, 0, 1920, 1080), c.companion)
    assert captured[2]["timed_out"] and not any(r["preferred"] for r in captured.values())


def test_title_import_only_fills_missing_ranked_names(tmp_path):
    s = DataStore(resources() / "tencent", tmp_path / "cache")
    s._resource("augments")["data"].pop("1045")
    file = tmp_path / "supplement.json"
    for invalid in ('{"1041":"替换名称"}', '{"1045":"<img>"}', '{"1045":"珠光护手"}',
                    '{"1045":"名称一","1045":"名称二"}', '{"999999":"伪造卡片"}'):
        file.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError):
            s.import_titles(file)
    file.write_text('{"1045":"本地补充示例"}', encoding="utf-8")
    assert s.import_titles(file) == 1 and s.title_revision == 1
    assert s.augments()["1045"]["name"] == "本地补充示例"
    assert DataStore(s.bundled, s.cache).augments()["1045"]["name"] == "炼狱导管"
