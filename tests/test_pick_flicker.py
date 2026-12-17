"""Deterministic capture/OCR replays; these do not claim live-game validation."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
import inspect
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from haikesi.app import CardOverlay, pick_text, tier_color
from haikesi.controller import SHOP_OPEN, present_offer
from haikesi.recognition import FrameContext
from haikesi.vision.detector import Offer
from haikesi.vision.window import Rect
from test_controller import FakeSignal, bare_vision


@pytest.mark.parametrize("grade,expected", [
    ("S", "#ff465d"), ("S+", "#ff465d"), ("A", "#ffca54"), ("A-", "#ffca54"),
    ("B", "#36eea4"), ("C", "#c4d8ef")])
def test_pick_grade_palette_and_hero_only_text(grade, expected):
    row = {"hero_name": "斯维因", "tier": grade, "rank": 1, "pick": .1917,
           "overall_win": .5964, "overall_stat_date": "2026-12-12"}
    assert tier_color(grade).name() == expected
    assert pick_text(row) == (grade, "斯维因", "强化排名  第 1 名")
    assert "同稀有度" in pick_text(dict(row, rank_scope="hero_rarity"))[-1]
    for variant in (dict(row, pending=True), dict(row, tier=None), dict(row, rank=None),
                    dict(row, hero_name=None, message="请选择英雄")):
        badge, title, detail = pick_text(variant)
        assert not badge and "胜率" not in title + detail and "%" not in title + detail


def scene():
    frame = np.full((1080, 1920, 3), 20, np.uint8)
    boxes = [(200 + 400*i, 400, 500 + 400*i, 450) for i in range(3)]
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        frame[y0:y1, x0:x1] = 60 + i*30
    return frame, Offer(["a", "b", "c"], [""]*3, [100.0]*3, boxes,
                        at=0, source="cache", observation=1)


def replay(results, *, frames=None, busy_from=None):
    """Each tick is a real fresh capture; OCR completes on the following tick."""
    clock = SimpleNamespace(now=100.0, tick=0)
    vision = bare_vision()
    vision.configure(FrameContext("session", 1, (0, 0, 1920, 1080), "157", clock.now))
    class Stop:
        def is_set(self):
            return clock.tick >= len(results)
        def wait(self, seconds):
            clock.now = round(clock.now + seconds, 6)
            clock.tick += 1
    class TimedSignal(FakeSignal):
        def __init__(self):
            super().__init__()
            self.times = []
        def emit(self, packet):
            super().emit(packet)
            self.times.append(clock.now)
    vision.stop = Stop()
    vision.events = SimpleNamespace(hidden=TimedSignal(), offer=TimedSignal(), shop_open=TimedSignal(),
                                    capture_status=FakeSignal())
    base, _ = scene()
    backend = Mock()
    backend.get.side_effect = lambda: SimpleNamespace(
        image=frames[clock.tick] if frames is not None else base,
        rect=Rect(0, 0, 1920, 1080), captured_at=clock.now, sequence=clock.tick, generation=1)
    pool = Mock()
    def submit(*_):
        tick = clock.tick
        return SimpleNamespace(done=lambda: busy_from is None or tick < busy_from,
                               result=lambda: results[tick])
    pool.submit.side_effect = submit
    with patch("haikesi.controller.WindowCapture", return_value=backend), \
         patch("haikesi.controller.concurrent.futures.ThreadPoolExecutor", return_value=pool), \
         patch("haikesi.controller.win.is_foreground", return_value=True), \
         patch("haikesi.controller.time.monotonic", side_effect=lambda: clock.now):
        vision.run()
    return vision.events


def test_shop_and_card_transitions_never_republish_an_old_pick():
    _, offer = scene()
    events = replay([offer, SHOP_OPEN, SHOP_OPEN, None, None, offer, offer])
    assert events.shop_open.times == [100.2, 100.3]
    assert events.hidden.times == [100.0, 100.4]
    assert events.offer.times == [100.1, 100.6]


def test_unchanged_cached_offer_remains_visible_across_five_second_recheck():
    _, offer = scene()
    events = replay([offer]*65)
    assert len(events.offer.packets) == 64
    assert all(not any(packet[2][2]) for packet in events.offer.packets)
    # Only the initial capture-epoch reset, no periodic disappearance.
    assert len(events.hidden.packets) == 1


def test_five_second_highlight_replay_has_no_hide_show_cycles():
    frame, offer = scene()
    highlight = frame.copy()
    highlight[400:450, 600:900] += 5
    events = replay([offer]*51, frames=[frame if i % 2 == 0 else highlight for i in range(51)])
    assert len(events.offer.packets) == 50
    assert all(not any(packet[2][2]) for packet in events.offer.packets)
    assert len(events.hidden.packets) == 1


def test_isolated_ocr_miss_keeps_confirmed_cards():
    _, offer = scene()
    events = replay([offer, None, offer, offer, None, offer, offer])
    assert len(events.hidden.packets) == 1
    assert len(events.offer.packets) == 4


@pytest.mark.parametrize("scenario", ["single", "group", "missing"])
def test_reroll_keeps_windows_in_place_but_removes_stale_ratings(scenario):
    _, original = scene()
    mid = replace(original, observation=2)
    if scenario == "single":
        mid.pending_columns = (False, True, False)
    elif scenario == "group":
        mid.group_changed = True
        mid.slots = [None] * 3
    else:
        mid.slots = ["a", None, "c"]
    events = replay([original, mid, mid, mid, replace(original, observation=3), original])
    assert len(events.hidden.packets) == 1
    cards = [Mock() for _ in range(4)]
    def rows(_store, _hero, ids):
        return [dict(id=value, tier="S", preferred=all(ids)) for value in ids]
    with patch("haikesi.controller.recommend", side_effect=rows):
        for packet in events.offer.packets:
            _, offer, revoked = packet[2]
            present_offer(cards, None, "20", offer, revoked, Rect(0, 0, 1920, 1080))
    for i, card in enumerate(cards[:3]):
        card.hide.assert_not_called()
        assert card.present.call_count == 5
        pending = card.present.call_args_list[2].args[0]
        assert not pending["preferred"]
        if i == 1 or scenario == "group":
            assert pending == {"pending": True, "preferred": False, "id": None}
        assert card.present.call_args.args[0]["id"] == original.slots[i]
    cards[3].present.assert_not_called()


@pytest.mark.parametrize("busy", [False, True])
def test_persistent_ocr_miss_expires_even_if_next_inference_is_busy(busy):
    _, offer = scene()
    events = replay([offer] + [None]*10, busy_from=2 if busy else None)
    assert events.offer.packets
    # First missed source frame is 100.1; OCR completes at 100.2.
    assert events.hidden.packets[1][2] is None
    assert .35 <= events.hidden.times[1] - 100.1 <= .5


def test_card_animation_does_not_revoke_without_confirmed_ocr_change():
    frame, offer = scene()
    reroll = frame.copy()
    reroll[400:450, 600:900] = 250
    gone = np.full_like(frame, 20)
    gone[900:, :300] = 150  # The game continues after the card panel closes.
    events = replay([offer]*5, frames=[frame, frame, reroll, gone, gone], busy_from=1)
    assert len(events.hidden.packets) == 1


def test_cached_offer_remains_visible_during_pixel_animation():
    frame, offer = scene()
    changed = frame.copy()
    changed[400:450, 600:900] = 250
    events = replay([offer]*6, frames=[frame, frame, changed, frame, frame, frame])
    assert events.offer.packets[-1][2][2] == (False, False, False)


def _check_overlay_reuse():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    card = CardOverlay(0)
    row = {"tier": "S", "rank": 1, "pick": .25, "preferred": True}
    box = (600, 400, 900, 450)
    rect = Rect(0, 0, 1920, 1080)
    try:
        with patch.object(card, "setGeometry", wraps=card.setGeometry) as position, \
             patch.object(card, "update", wraps=card.update) as update:
            card.present(row, box, rect)
            app.processEvents()
            position.reset_mock()
            update.reset_mock()
            for _ in range(50):
                card.present(dict(row), box, rect)
            position.assert_not_called()
            update.assert_not_called()
            card.present(dict(row, preferred=False), box, rect)
            update.assert_called_once()
            position.assert_not_called()
            card.hide()
            card.present(row, box, rect)
            assert card.isVisible()
            assert position.called
            original = card._presented_rect
            card.options["card_anchor"] = "above"
            card.present(row, box, rect)
            higher = card._presented_rect
            assert higher.left == original.left and higher.bottom < original.top
            assert higher.top >= rect.top
            card.options["size"] = 135
            card.present(row, (200, 260, 400, 290), Rect(0, 0, 1280, 720))
            assert card._presented_rect.width < .342 * 720
    finally:
        card.close()
        app.processEvents()


def test_overlay_reuses_unchanged_window_and_repaints_new_data():
    # A QApplication keeps its platform for its entire lifetime. Isolate the
    # offscreen test so the later native WGC test can create a Windows HWND.
    code = ("from unittest.mock import patch\n"
            "from haikesi.app import CardOverlay\n"
            "from haikesi.vision.window import Rect\n" +
            inspect.getsource(_check_overlay_reuse) + "\n_check_overlay_reuse()\n")
    result = subprocess.run([sys.executable, "-c", code],
                            cwd=Path(__file__).resolve().parents[1],
                            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
