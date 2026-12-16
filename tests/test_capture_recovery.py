"""Deterministic WGC session recovery, without real windows, pixels or input."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from haikesi.recognition import FrameContext
from haikesi.vision.window import Rect
from test_controller import bare_vision
from test_pick_flicker import scene


def replay(ticks, sample, *, foreground=lambda tick: True, enabled=lambda tick: True):
    """One tick is 100 ms. A new session restarts both its generation and sequence."""
    vision = bare_vision()
    base = FrameContext("session", 1, (0, 0, 1920, 1080), "26", 0.)
    frame, offer = scene()
    blank = frame.copy()
    blank.fill(0)
    now = SimpleNamespace(tick=0)
    log = SimpleNamespace(opened=[], closed=[], statuses=[], hidden=[], offers=[])

    def configure():
        # Like Controller.tick(), refresh captured_at without changing identity.
        vision.configure(replace(base, captured_at=now.tick / 10) if enabled(now.tick) else None)

    def wait(_):
        now.tick += 1
        configure()

    def signal(record):
        return SimpleNamespace(emit=lambda packet: record.append((now.tick, packet[2])))

    def open_session(hwnd, max_age):
        log.opened.append((now.tick, hwnd, max_age))
        ordinal = len(log.opened)
        sequence = 0

        def get():
            nonlocal sequence
            value = sample(now.tick, ordinal)
            if value is None:
                return None
            sequence += 1
            return SimpleNamespace(image=blank if value == "blank" else frame, rect=Rect(*base.geometry),
                                   captured_at=now.tick / 10 - (1 if value == "stale" else 0),
                                   generation=1, sequence=sequence)

        return SimpleNamespace(get=get, close=lambda: log.closed.append((now.tick, ordinal)))

    def submit(_fn, _frame, ctx):
        # A completion becomes available on the next capture tick.
        return SimpleNamespace(done=lambda: True, result=lambda: replace(offer, at=ctx.captured_at))

    vision.events = SimpleNamespace(hidden=signal(log.hidden), offer=signal(log.offers),
                                    capture_status=signal(log.statuses))
    vision.stop = SimpleNamespace(is_set=lambda: now.tick >= ticks, wait=wait)
    pool = Mock()
    pool.submit.side_effect = submit
    configure()
    with patch("haikesi.controller.WindowCapture", side_effect=open_session), \
         patch("haikesi.controller.concurrent.futures.ThreadPoolExecutor", return_value=pool), \
         patch("haikesi.controller.win.is_foreground", side_effect=lambda _: foreground(now.tick)), \
         patch("haikesi.controller.capture.grab") as desktop, \
         patch("haikesi.controller.capture.is_blank", side_effect=lambda image: image is blank), \
         patch("haikesi.controller.time.monotonic", side_effect=lambda: now.tick / 10):
        vision.run()
    desktop.assert_not_called()
    assert [n for _, n in log.closed] == list(range(1, len(log.opened) + 1))
    assert all(hwnd == base.hwnd and age == .4 for _, hwnd, age in log.opened)
    log.statuses = [(tick, status.code) for tick, status in log.statuses]
    log.starts = [tick for tick, _, _ in log.opened]
    return log


def test_wedged_wgc_reopens_same_target_without_refocus_or_stale_result():
    log = replay(30, lambda tick, session: True if tick < 2 or session > 1 else None)
    assert log.starts[0] == 0 and len(log.starts) == 2
    reopened = log.starts[1]
    assert 17 <= reopened - 2 <= 18
    assert log.statuses == [(0, "FRAME_READY"), (2, "CAPTURE_WAITING_FRAMES"), (reopened, "FRAME_READY")]
    assert log.hidden == [(0, None), (2, None)]
    assert [(tick, data[1].at) for tick, data in log.offers[:2]] == [(1, 0.), (reopened+1, reopened/10)]


def test_permanent_no_frames_backoff_is_bounded_even_with_context_refresh():
    log = replay(220, lambda *_: None)
    delays = [b-a for a, b in zip(log.starts, log.starts[1:])]
    assert len(delays) >= 5 and 17 <= delays[0] <= 18 and 33 <= delays[1] <= 34
    assert all(51 <= delay <= 52 for delay in delays[2:])
    assert log.statuses == [(0, "CAPTURE_WAITING_FRAMES")] and not log.offers


def test_transient_gaps_clear_when_fresh_frames_arrive():
    log = replay(64, lambda tick, _: True if tick % 15 in (0, 1) else None)
    assert log.starts == [0]
    assert [tick for tick, _ in log.offers] == [1, 16, 31, 46, 61]
    assert [tick for tick, _ in log.hidden] == [0, 2, 17, 32, 47, 62]


def test_recovery_during_backoff_resets_wait_for_a_later_stall():
    log = replay(70, lambda tick, session: True if tick in (40, 41) or session >= 3 else None)
    assert len(log.starts) == 3 and 59 <= log.starts[-1] <= 60
    assert log.statuses[1:3] == [(40, "FRAME_READY"), (42, "CAPTURE_WAITING_FRAMES")]
    assert log.offers[0][0] == 41 and log.offers[1][0] == log.starts[-1] + 1


@pytest.mark.parametrize("reason", ["foreground", "mode"])
def test_no_watchdog_restart_while_capture_disabled(reason):
    log = replay(60, lambda tick, session: True if tick < 2 or session > 1 else None,
                 foreground=lambda tick: reason != "foreground" or tick < 6 or tick >= 55,
                 enabled=lambda tick: reason != "mode" or tick < 6 or tick >= 55)
    assert log.starts == [0, 55] and log.closed[0] == (6, 1)
    assert log.statuses[-2:] == [(6, "TARGET_BACKGROUND"), (55, "FRAME_READY")]
    assert [tick for tick, _ in log.offers][:2] == [1, 56]


def test_invalid_frame_after_stall_is_never_sent_to_ocr():
    log = replay(30, lambda _, session: {1: None, 2: "stale"}.get(session, True))
    assert len(log.starts) == 3
    assert log.statuses[1] == (log.starts[1], "FRAME_STALE")
    assert (log.starts[1], None) in log.hidden and log.offers[0][0] == log.starts[2] + 1


def test_blank_surface_hides_immediately_and_never_replays_pending_ocr():
    log = replay(12, lambda tick, _: "blank" if tick in (3, 4) else True)
    assert log.starts == [0] and (3, None) in log.hidden
    assert log.statuses == [(0, "FRAME_READY"), (3, "CAPTURE_EMPTY_FRAME"), (5, "FRAME_READY")]
    assert [tick for tick, _ in log.offers[:3]] == [1, 2, 6]
