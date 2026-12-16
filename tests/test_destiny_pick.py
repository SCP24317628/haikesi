"""No actual keystrokes, pointer reads, game windows, network, or desktop capture."""
from dataclasses import replace
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import QApplication

from haikesi import aramhex
from haikesi.app import HotkeyFilter
from haikesi.data import DataStore
from haikesi.destiny import DestinyClick, DestinyFrames
from haikesi.game import GameState
from haikesi.tab_panel import TabPanel
from haikesi.recognition import FrameContext, RecognitionEngine
from haikesi.runtime import resources
from haikesi.shop_overlay import ShopOverlay
from haikesi.vision import window as win
from haikesi.vision.detector import Calibration, Offer
from test_draft_chat_ui import ui
from test_release_vision import generated_cards, ocr


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("destiny"), client=object())


@pytest.mark.parametrize("size,index", [((1280, 720), 0), ((1920, 1080), 1), ((2560, 1440), 2),
                                         ((3440, 1440), 1), ((3840, 2160), 0)])
def test_ocr_pick_closure(store, size, index, tmp_path, ocr):
    engine = RecognitionEngine(store.augments(), resources() / "models", tmp_path, ocr=ocr)
    engine.reset(hero_id="21")
    ids = ["1388", "1344"]
    ids.insert(index, "3081")
    pixels = generated_cards(store.augments(), ids, size)
    origin = -size[0], 100
    ctx = FrameContext("round", 1, (*origin, *size), "21", 0)
    click = DestinyClick()
    results = []
    probe = DestinyFrames(Mock(emit=lambda packet: results.append(click.frame(*packet))))
    for t in (0, .12):
        row = engine.scan(pixels, origin)
        assert row and row.slots == ids
        probe.observe(replace(ctx, captured_at=t), pixels, row)
        click.sample(t, False, None)
    position = (origin[0] + round(size[0]/2 + (index-1)*.342*size[1]), origin[1]+round(.31*size[1]))
    click.sample(.16, True, position)
    click.sample(.23, False, position)
    empty = np.full_like(pixels, 91)
    for t in (.3, .48, .77):
        assert engine.scan(empty, origin) is None
        probe.observe(replace(ctx, captured_at=t), empty, None)
    assert results == [False, False, False, False, True]


@pytest.fixture
def match(ui, monkeypatch):
    c = ui.c
    mouse = Mock(return_value=False)
    position = Mock(return_value=(960, 413))
    active = Mock(return_value=123)
    monkeypatch.setattr(win, "find_game_window", lambda: 123)
    monkeypatch.setattr(win, "foreground_window", active)
    monkeypatch.setattr(win, "left_button_down", mouse)
    monkeypatch.setattr(win, "cursor_pos", position)
    monkeypatch.setattr(win, "client_rect", lambda _: win.Rect(0, 0, 1920, 1080))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(win, "place_guide", Mock())
    for widget in (c.destiny_hint, c.shop_overlay, c.detail):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    c.events.game.emit(GameState(True, "InProgress", "21", ["21"], "match", 2400, True, True))
    c.tick()
    ctx = c.current_context
    row = Offer(["1344", "3081", "1388"], [""]*3, [100]*3,
                Calibration.default(1920,1080).pixel_boxes(1920,1080))
    visible = np.full((1080,1920,3), 42, np.uint8)
    absent = np.full_like(visible, 97)
    probe = DestinyFrames(c.events.destiny_frame)

    def frame(t, offer=None, pixels=absent, revoked=()):
        ui.clock.return_value = 100 + t
        probe.observe(replace(ctx, captured_at=ui.clock()), pixels, offer, revoked)

    def sample(t, down, pos=(960, 413)):
        ui.clock.return_value = 100 + t
        mouse.return_value = down
        position.return_value = pos
        c.sample_destiny()

    def shop():
        context = replace(c.current_context, captured_at=ui.clock())
        c.vision.publish(c.events.shop_open, context, context)

    ui.frame, ui.sample, ui.shop = frame, sample, shop
    ui.row, ui.visible, ui.probe, ui.active = row, visible, probe, active
    c.companion.record_choices("21", row.slots)
    frame(0, row, visible)
    frame(.10, row, visible)
    assert c.destiny_timer.isActive()
    assert not c.destiny_hint.isVisible() and not c.companion.j.picks
    return ui


def test_fallback_notice_once_then_shop_and_session_reset(match):
    m, c = match, match.c
    m.sample(.15, True)
    m.sample(.23, False)
    m.frame(.3)
    c.tick()
    assert not c.destiny_hint.isVisible()
    m.frame(.76)
    c.tick()
    assert c.destiny_hint.isVisible() and c.destiny_inferred
    assert [v.name for v, _ in c.destiny_hint._destiny] == ["风暴狂涌", "视界专注"]
    assert c.companion.j.picks == c.companion.j.automatic == []
    assert c.destiny_hint.windowFlags() & Qt.WindowType.WindowTransparentForInput
    m.clock.return_value = 108.9
    c.tick()
    assert not c.destiny_hint.isVisible()
    m.shop()
    assert not c.shop_overlay._selected and len(c.shop_overlay._destiny) == 2
    assert c.shop_overlay.destiny_list.isVisible() and c.shop_overlay._guide.sets
    m.clock.return_value = 110
    c.tick()
    assert not c.destiny_hint.isVisible() and not c.shop_overlay.isVisible()
    assert not c.shop_overlay.destiny_list.isVisible()
    c.events.game.emit(replace(c.state, game_id="other"))
    c.tick()
    m.shop()
    assert not c.destiny_inferred and c.shop_overlay._destiny is None
    assert c.shop_overlay.isVisible() and not c.shop_overlay.destiny_list.isVisible()


@pytest.mark.parametrize("chosen", [[], ["1344"]])
def test_live_correction_closes_only_side_list(match, chosen):
    m, c = match, match.c
    m.sample(.15, True)
    m.sample(.23, False)
    m.frame(.3)
    m.frame(.76)
    m.shop()
    assert c.destiny_inferred and c.shop_overlay.destiny_list.isVisible()
    guide = c.shop_overlay._guide
    pages = c.companion
    pages.take((pages.request, {"augments": chosen, "selection_field": True}))
    c.tick()
    assert not c.destiny_inferred and not c.shop_overlay.destiny_list.isVisible()
    assert c.shop_overlay.isVisible() and c.shop_overlay._guide is guide
    assert not c.destiny_hint.isVisible()


@pytest.mark.parametrize("reason", ["saw", "wrong", "drag", "reroll", "lost", "stale", "focus",
                                    "held", "newrow", "revoke", "pending", "miss", "returns", "other", "hide"])
def test_do_not_guess(match, reason):
    m, c = match, match.c
    center = (960, 413)
    if reason == "other":
        c.companion.take((c.companion.request, {"augments": ["1344"], "selection_field": True}))
    if reason == "held":
        m.probe.clear()
        m.sample(.11, True)
        m.frame(.12, m.row, m.visible)
        m.frame(.21, m.row, m.visible)
    if reason != "saw":
        start = {"wrong": (620, 412), "reroll": (963, 825)}.get(reason, center)
        m.sample(.86 if reason == "stale" else .23, True, start)
        m.sample(.97 if reason == "stale" else .29, False, (1250, 410) if reason == "drag" else start)
    if reason == "lost":
        m.probe.clear()
    if reason == "focus":
        m.active.return_value = 777
        c.sample_destiny()
        m.active.return_value = 123
    if reason == "hide":
        c.toggle_overlays()
        c.toggle_overlays()
    if reason == "newrow":
        m.frame(.32, replace(m.row, slots=["1344", "1045", "1388"]), m.visible)
    if reason == "revoke":
        m.frame(.32, m.row, m.visible, (False, True, False))
    if reason == "pending":
        m.frame(.32, replace(m.row, pending_columns=(False, True, False)), m.visible)
    if reason == "miss":
        m.frame(.38, pixels=m.visible)
        m.frame(.97, pixels=m.visible)
    else:
        m.frame(1.0 if reason == "stale" else .38)
        if reason == "returns":
            m.frame(.55, m.row, m.visible)
        m.frame(1.5 if reason == "stale" else .91)
    c.tick()
    m.shop()
    assert not c.destiny_hint.isVisible() and not c.destiny_inferred
    assert c.shop_overlay._destiny is None and "3081" not in c.companion.j.picks
    assert c.shop_overlay.isVisible() and not c.shop_overlay.destiny_list.isVisible()


@pytest.mark.parametrize("source", ["confirmed", "manual", "shop", "late"])
def test_explicit_and_manual_take_precedence(match, source):
    m, c, pages = match, match.c, match.c.companion
    if source == "shop":
        m.shop()
        assert c.shop_overlay.isVisible() and not c.shop_overlay.destiny_list.isVisible()
    if source == "manual":
        pages.field.setCurrentText("命运之武器")
        pages.confirm()
    else:
        if source == "late":
            m.sample(.15, True)
            m.sample(.23, False)
            m.frame(.3)
            m.frame(.75)
            c.tick()
            assert c.destiny_inferred
        pages.take((pages.request, {"augments": ["3081"], "selection_field": True}))
    c.tick()
    assert not c.destiny_inferred and pages.j.picks == ["3081"]
    assert c.destiny_hint.isVisible() == (source != "shop")
    assert c.shop_overlay.destiny_list.isVisible() == (source == "shop")
    m.shop()
    assert len(c.shop_overlay._destiny) == 2 and not c.destiny_hint.isVisible()
    assert c.shop_overlay.destiny_list.isVisible() and c.shop_overlay._guide.sets
    if source == "manual":
        pages.action(QUrl("local:remove/3081"))
        c.tick()
        assert not c.destiny_hint.isVisible() and c.shop_overlay._destiny is None
        assert c.shop_overlay.isVisible() and not c.shop_overlay.destiny_list.isVisible()


def test_tab_uses_confirmed_picks_and_leaves_shop_guides_visible(match, monkeypatch):
    c = match.c
    monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda vk: vk == 9))
    c.companion.record_choices("21", ["3081", "1029", "3086"])
    c.poll_guide_keys()
    assert c.detail.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert c.detail.isVisible() and c.detail._hero.name == "厄运小姐"
    assert len(c.detail._best) == 3 and not c.detail._picks
    c.companion.action(QUrl("local:add/3081"))
    match.shop()
    c.poll_guide_keys()
    assert "3081" in c.detail._picks
    assert c.shop_overlay.isVisible() and c.shop_overlay.destiny_list.isVisible()
    panel = c.detail._presented_rect
    assert c.shop_overlay._presented_rect.bottom < panel.top
    assert c.shop_overlay.destiny_list._presented_rect.right < panel.left


def test_all_heroes_fit_compact_guide_and_destiny_rows(store, monkeypatch):
    app = QApplication.instance() or QApplication([])
    d = TabPanel()
    d.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(win, "set_window_rect", Mock())
    hint = ShopOverlay(pure_mode=True, hint=True)
    hint.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    hint.set_context(selected=["3081"])
    try:
        for hero in store.heroes():
            d.present(store, hero, win.Rect(-1280, 0, 1280, 720), [], ["gold"])
            assert d.isVisible() and d._presented_rect.left >= -275 and d._presented_rect.bottom <= 490
            assert len(d._best) == 3
            hint.present(store, hero, win.Rect(-1280, 0, 1280, 720))
            app.processEvents()
            assert hint.isVisible() == bool(aramhex.destiny_items(hero)), hero
            if hint.isVisible():
                assert [item.id for item, _ in hint._destiny] == [v["item"] for v in aramhex.destiny_items(hero)]
                assert -1280 < hint._presented_rect.left < hint._presented_rect.right < 0
    finally:
        d.hide()
        hint.hide()
