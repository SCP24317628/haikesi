"""Offline user journeys. Synthetic game and GUI state only."""
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from haikesi.app import MainWindow, SettingsDialog, read_options
from haikesi.controller import Controller, present_offer
from haikesi.data import DataStore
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


def test_round_clears_without_history(control):
    c = control
    p = c.companion
    state = GameState(True, "ChampSelect", "51", ["51", "99"], "12", 2400, True, False,
                      Path("FakeGame"), bench_ids=["50", "22"])
    c.events.game.emit(state)
    assert p.tabs.currentWidget() is p.draft
    state.phase, state.in_game = "InProgress", True
    c.events.game.emit(state)
    assert p.j.key and p.j.hero == "51"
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
    assert not p.j.key and not p.j.picks and not p.live
    assert not hasattr(p, "past") and not hasattr(p.j, "history")
    assert not (c.directory / "journal.json").exists()
    assert not p.j.path.exists()


def test_old_snapshot_cannot_contaminate_next_match(control):
    c = control
    p = c.companion
    for match in ("1", "2"):
        c.events.game.emit(GameState(True, "InProgress", "51", ["51"], match, 2400, True, True))
        if match == "1":
            token = p.request
    p.take((token, {"items": ["3089"], "augments": ["1045"], "result": "win"}))
    assert not p.live and not p.j.picks
    assert not p.context("51")[0]


def test_round_cards_expose_only_valid_actions_and_local_artwork(control):
    p = control.companion
    assert not p.add.isEnabled() and "等待海克斯对局" in p.current.toPlainText()
    p.j.enter("sample", "99")
    p.j.live({"augments": ["1045"]})
    p.j.change("1092")
    p.j.last_choices = ["1045", "1092", "1048"]
    p.render()
    current = p.current.toHtml()
    assert "local:remove/1092" in current and "local:remove/1045" not in current
    assert "local:add/1048" in current and "local:add/1045" not in current
    assert "灼烧暴击流" in p.current.toPlainText()
    for browser in (p.current, p.atlas):
        html = browser.toHtml()
        assert 'src="file:' in html and 'src="http' not in html
    assert "local:view/1048" in p.atlas.toHtml()
    p.action(QUrl("local:view/1048"))
    assert "local:all/" in p.atlas.toHtml() and "暴击爆发流" in p.atlas.toPlainText()


def test_no_personal_results_in_navigation_settings_or_atlas(control):
    c = control
    p = c.companion
    assert "战绩" not in c.view.tabs.controls
    assert all(btn.accessibleName() != "我的战绩" for btn in c.view.tabs.controls.values())
    assert "history" not in SettingsDialog(c.settings, c.view).controls
    assert "个人战绩" not in p.atlas.toPlainText() and "用过" not in p.atlas.toPlainText()
    p.action(QUrl("local:view/1045"))
    assert "个人记录" not in p.atlas.toPlainText() and "用过" not in p.atlas.toPlainText()
    for verb in ("undo", "win", "loss"):
        p.action(QUrl(f"local:{verb}/0"))
    assert not p.j.path.exists()


def test_old_history_option_is_ignored_without_resetting_other_settings(control):
    import json
    c = control
    path = c.settings.path.with_name("display.json")
    old = dict(history=True, card_anchor="above", size=110, shop_align="left",
               shop_size="small", tab_side="left", auto_program_update=False,
               report_enabled=True, report_games=20)
    path.write_text(json.dumps(old), encoding="utf-8")
    settings = SettingsDialog(c.settings, c.view)
    settings.accept()
    expected = {k: v for k, v in old.items() if k != "history"}
    for saved in (json.loads(path.read_bytes()), read_options(c.settings)):
        assert "history" not in saved
        assert {k: saved[k] for k in expected} == expected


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
    for key in ("card_anchor", "shop_align", "shop_size", "tab_side"):
        settings.controls[key].setCurrentIndex(2 if key == "shop_size" else 1)
    settings.speed.setCurrentIndex(0)
    settings.accept()
    c.view.options = read_options(c.settings)
    c.apply_settings()
    assert c.shop_overlay.options["shop_align"] == "left" and c.detail.side == "left"
    assert c.shop_overlay.options["shop_size"] == "large"
    assert c.cards[0].options["card_anchor"] == "above" and c.cards[0].options["compact"]
    assert c.vision.interval == .16
    c.toggle_overlays()
    assert c.overlays_hidden and c.vision.context is None
    c.toggle_overlays()
    assert not c.overlays_hidden


def offer():
    return Offer(["1041", "1045", None], ["A", "B", "private"], [100, 100, 0],
                 [(x, 415, x+310, 465) for x in (433, 805, 1175)], timed_out=(False, False, True))


def test_no_capture_shortcut_or_feedback_images(control):
    c = control
    assert c.shortcuts == (c.report_key, c.match_key, c.opponent_key, c.draft_coach_key, c.match_coach_key)
    assert not hasattr(c, "feedback_key") and not hasattr(c, "save_feedback")
    assert not hasattr(c.vision, "request_feedback")
    assert not (c.directory / "feedback").exists()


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


def test_reasons_follow_observed_rounds_without_repainting_identical_frames(control, monkeypatch):
    c, p = control, control.companion
    state = GameState(True, "InProgress", "51", ["51"], "843", 2400, True, True, Path("Fake"))
    c.events.game.emit(state)
    p.take((p.request, {"augments": ["1045", "1048"], "items": ["3031"]}))

    def show(ids):
        rows = c.store.recommend("51", ids)
        p.advise(rows, "51", ids)
        return rows

    ids = ["1092", "3123", "1336"]
    rows = show(ids)
    assert "炼狱导管" in rows[0]["reason"] and "重叠" in rows[1]["reason"]
    assert rows[2]["preferred"]
    guidance = p.current.toPlainText().split("搭配与后续选择")[-1]
    assert "珠光手镯" not in guidance and "易损" in guidance
    p.details()
    for browser in (p.current, c.detail.browser):
        text = browser.toPlainText()
        assert "灼烧可暴击" in text and "效果重叠" in text
        assert "本轮首选" in text and "可重随" in text and "local:add/1092" in browser.toHtml()
    with monkeypatch.context() as patch:
        patch.setattr(p, "render", lambda: pytest.fail("Repeated offer should not trigger a new layout"))
        for _ in range(30):
            assert show(ids) == rows
    show([*ids, None])
    assert "本轮首选" not in p.current.toPlainText()
    show(ids)
    c.hide_cards()
    assert "本轮首选" not in p.current.toPlainText() and p.j.last_choices == ids
    show(ids)
    c.hide_cards((True, False, False))
    assert not p.choice_reasons and not p.j.last_choices
    show(ids)
    p.action(QUrl("local:add/1092"))
    assert not p.choice_reasons and "本轮首选" not in p.current.toPlainText()
    assert "local:remove/1092" in p.current.toHtml()
    assert "local:remove/1045" not in p.current.toHtml()
    show(["3170", "3171", "3172"])
    assert not p.choice_reasons
    state.game_id = "844"
    c.events.game.emit(state)
    assert not p.choice_reasons and not p.j.last_choices and "炼狱导管" not in p.current.toPlainText()


def test_reason_details_escape_local_titles_and_hide_outdated_purchases(control):
    p = control.companion
    control.events.game.emit(GameState(True, "InProgress", "51", ["51"], "551", 2400, True, True))
    ids = ["1092", "3123", "1336"]
    p.take((p.request, {"items": ["3031"]}))
    p.advise(control.store.recommend("51", ids), "51", ids)
    assert "已买「无尽之刃」" in p.current.toPlainText()
    control.events.game.emit(control.state)
    p.take((p.request, {"items": [], "gold": 10}))
    assert "已买" not in p.current.toPlainText()
    p.choice_reasons = {"1092": ("", '<img src="http://example.invalid">')}
    p.render()
    assert '<img src="http' in p.current.toPlainText()
    assert 'src="http' not in p.current.toHtml()


def test_offer_and_shop_share_live_teams_without_carrying_them_to_next_match(control):
    c, p = control, control.companion
    state = GameState(True, "InProgress", "115", ["115", "1", "4", "22", "51"],
                      "845", 2400, True, True, Path("Fake"))
    c.events.game.emit(state)
    p.take((p.request, {"level": 3, "game_time": 45, "enemies": ["12", "201"]}))
    ids = ["1030", "1045", "1048"]
    rows = c.store.recommend("115", ids)
    p.advise(rows, "115", ids)
    p.details()
    assert rows[1]["preferred"]
    for page in (p.current, c.detail.browser):
        assert all(t in page.toPlainText() for t in ("黯炎火炬", "卢登的回声", "兰德里的折磨"))
    p.action(QUrl("local:add/1030"))
    assert "下一件 · 卢登的回声" in p.current.toPlainText()
    c.events.game.emit(state)
    live = {"items": ["6655"], "level": 9, "gold": 3300, "enemies": ["11", "24"]}
    p.take((p.request, live))
    assert "下一件 · 中娅沙漏" in p.current.toPlainText()
    c.shop_overlay.set_context(*p.context("115"))
    c.shop_overlay.present(c.store, "115", Rect(0, 0, 1920, 1080))
    assert c.shop_overlay._advice.target == "3157"
    c.events.game.emit(state)
    live.update(level=16, enemies=["1", "4"], enemy_items=[["4401"], ["3065"]])
    p.take((p.request, live))
    c.shop_overlay.set_context(*p.context("115"))
    assert c.shop_overlay._advice.target == "3135"
    assert "下一件 · 虚空之杖" in p.current.toPlainText() and "后期补强" in p.current.toPlainText()
    live["enemy_items"][1].clear()
    assert c.shop_overlay._context["enemy_items"][1] == ("3065",)
    state.game_id, state.team_ids = "846", ["115"]
    c.events.game.emit(state)
    assert "虚空之杖" not in p.current.toPlainText() and not p.context("115")[0]
