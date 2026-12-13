from __future__ import annotations

import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from haikesi.capture_status import (
    CaptureFailure, CapturedFrame, ProcessEvidence, TargetEvidence, SafeTargetCapture,
    evaluate_target, failure_status, fully_on_monitors, validate_frame,
)


def target(**changes):
    result = TargetEvidence(
        hwnd=42,
        process=ProcessEvidence(101, r"D:\League\Game\League of Legends.exe", 8192, 0xFFFFFFFE, 100),
        own_process=ProcessEvidence(202, r"D:\Haikesi\Haikesi.exe", 8192, 0xFFFFFFFE, 50),
        window_class="RiotWindowClass", foreground=True,
        rect=(0, 0, 1920, 1080), monitors=((0, 0, 1920, 1080),))
    return replace(result, **changes)


def frame(t=None, **changes):
    t = t or target()
    result = CapturedFrame(SimpleNamespace(shape=(t.rect[3], t.rect[2], 3)), t.hwnd, t.process.pid,
                           t.rect, "wgc", time.monotonic(), True, t.process.started)
    return replace(result, **changes)


class PreflightTests(unittest.TestCase):
    def test_window_and_executable_both_required(self):
        self.assertTrue(evaluate_target(target()).allowed)
        self.assertEqual(evaluate_target(target(window_class="RCLIENT")).code, "TARGET_MISMATCH")
        p = replace(target().process, executable=r"C:\Windows\notepad.exe")
        self.assertEqual(evaluate_target(target(process=p)).code, "TARGET_MISMATCH")

    def test_client_has_distinct_class_and_executable(self):
        t = target(process=replace(target().process, executable=r"D:\League\LeagueClientUx.exe"), window_class="RCLIENT")
        self.assertTrue(evaluate_target(t, kind="client").allowed)
        self.assertFalse(evaluate_target(t, kind="game").allowed)

    def test_low_integrity_is_evidence_not_proof_of_capture_failure(self):
        t = target(own_process=replace(target().own_process, integrity=4096),
                   process=replace(target().process, integrity=12288))
        s = evaluate_target(t)
        self.assertTrue(s.allowed)
        self.assertEqual(s.code, "READY_WITH_DIAGNOSTIC")
        self.assertIn("助手为低权限", s.warnings[0])
        self.assertIn("目标为高权限", s.warnings[0])
        self.assertFalse(s.safe_details()["target_protected"])

    def test_access_denial_does_not_falsely_label_process_protected(self):
        t = target(process=ProcessEvidence(101, identity_error=5))
        s = evaluate_target(t)
        self.assertEqual(s.code, "TARGET_ACCESS_DENIED")
        self.assertFalse(s.allowed)
        self.assertIsNone(s.safe_details()["target_protected"])
        self.assertIn("未确认", s.message)

    def test_known_process_protection_reported_separately(self):
        t = target(process=replace(target().process, protection=3))
        s = evaluate_target(t)
        self.assertTrue(s.allowed)
        self.assertTrue(s.safe_details()["target_protected"])
        self.assertIn("已确认", s.warnings[-1])

    def test_unknown_integrity_does_not_guess_high_privilege(self):
        t = target(process=replace(target().process, integrity=None, integrity_error=5))
        s = evaluate_target(t)
        self.assertTrue(s.allowed)
        self.assertIn("无法读取", s.warnings[0])

    def test_desktop_pixels_rejected_even_if_target_is_foreground(self):
        for backend in ("mss", "desktop", "bitblt", "printwindow"):
            s = evaluate_target(target(), backend=backend)
            self.assertFalse(s.allowed)
            self.assertEqual(s.code, "DESKTOP_PIXELS_UNVERIFIED")

    def test_hidden_and_background_targets_are_never_captured(self):
        for update, code in (({"exists": False}, "TARGET_CLOSED"), ({"minimized": True}, "TARGET_HIDDEN"),
                             ({"cloaked": True}, "TARGET_HIDDEN"), ({"visible": False}, "TARGET_HIDDEN"),
                             ({"foreground": False}, "TARGET_BACKGROUND")):
            with self.subTest(update=update):
                self.assertEqual(evaluate_target(target(**update)).code, code)

    def test_capture_exclusion_is_not_bypassed(self):
        for affinity in (1, 0x11):
            self.assertEqual(evaluate_target(target(affinity=affinity)).code, "TARGET_CAPTURE_EXCLUDED")

    def test_dpi_virtualized_coordinates_are_not_accepted_as_physical_pixels(self):
        self.assertEqual(evaluate_target(target(dpi_awareness=0)).code, "CAPTURE_DPI_UNAWARE")
        self.assertEqual(evaluate_target(target(dpi_awareness=1)).code, "CAPTURE_DPI_UNAWARE")
        self.assertTrue(evaluate_target(target(dpi_awareness=2)).allowed)

    def test_sanitized_diagnostics_never_include_full_paths(self):
        safe = evaluate_target(target()).safe_details()
        self.assertEqual(safe["executable"], "league of legends.exe")
        self.assertNotIn("D:\\", str(safe))


class MonitorGeometryTests(unittest.TestCase):
    def test_negative_coordinates_and_adjacent_screens(self):
        monitors = ((-1920, 0, 1920, 1080), (0, 0, 1920, 1080))
        self.assertTrue(fully_on_monitors((-1000, 100, 1800, 800), monitors))

    def test_virtual_desktop_bounding_box_does_not_hide_a_monitor_gap(self):
        monitors = ((-1920, 0, 1920, 1080), (100, 0, 1920, 1080))
        self.assertFalse(fully_on_monitors((-1000, 100, 1800, 800), monitors))

    def test_offset_vertical_screen_gap_is_not_visible(self):
        monitors = ((-1920, 0, 1920, 1080), (0, 500, 1920, 1080))
        self.assertFalse(fully_on_monitors((-100, 100, 500, 800), monitors))

    def test_partial_offscreen_and_invalid_area_rejected(self):
        for rect in ((-20, 0, 1920, 1080), (0, 0, 1920, 1200), (0, 0, 0, 100)):
            self.assertFalse(fully_on_monitors(rect, ((0, 0, 1920, 1080),)))
        self.assertFalse(evaluate_target(target(rect=(-20, 0, 1920, 1080))).allowed)


class FrameValidationTests(unittest.TestCase):
    def test_verified_window_frame_accepted(self):
        self.assertEqual(validate_frame(frame(), target(), target()).code, "FRAME_READY")

    def test_window_binding_mandatory(self):
        self.assertEqual(validate_frame(frame(window_bound=False), target(), target()).code, "FRAME_SOURCE_UNVERIFIED")

    def test_wrong_hwnd_pid_or_reused_process_rejected(self):
        for f in (frame(hwnd=77), frame(pid=88), frame(process_started=99)):
            self.assertFalse(validate_frame(f, target(), target()).allowed)
        replaced = target(process=replace(target().process, started=101))
        self.assertEqual(validate_frame(frame(), target(), replaced).code, "FRAME_TARGET_CHANGED")

    def test_target_moved_during_capture_rejected(self):
        before = target(rect=(0, 0, 800, 600))
        after = target(rect=(50, 50, 800, 600))
        self.assertEqual(validate_frame(frame(before), before, after).code, "FRAME_TARGET_CHANGED")

    def test_backend_geometry_and_pixels_must_match_client(self):
        self.assertEqual(validate_frame(frame(rect=(10, 0, 1920, 1080)), target(), target()).code, "FRAME_GEOMETRY_MISMATCH")
        f = frame(pixels=SimpleNamespace(shape=(720, 1280, 3)))
        self.assertEqual(validate_frame(f, target(), target()).code, "FRAME_SIZE_MISMATCH")
        f = frame(pixels=SimpleNamespace(shape=(1080, 1920, 4)))
        self.assertEqual(validate_frame(f, target(), target()).code, "FRAME_SIZE_MISMATCH")

    def test_old_future_or_nan_timestamps_not_accepted(self):
        self.assertEqual(validate_frame(frame(captured_at=97), target(), target(), now=100).code, "FRAME_STALE")
        self.assertEqual(validate_frame(frame(captured_at=101), target(), target(), now=100).code, "FRAME_STALE")
        self.assertEqual(validate_frame(frame(captured_at=float("nan")), target(), target(), now=100).code, "FRAME_STALE")
        self.assertEqual(validate_frame(frame(captured_at="bad"), target(), target(), now=100).code, "FRAME_STALE")

    def test_missing_frame_metadata_does_not_raise_an_unhandled_attribute_error(self):
        self.assertEqual(validate_frame(None, target(), target()).code, "FRAME_METADATA_MISSING")

    def test_foreground_change_while_capture_pending_rejects_frame(self):
        self.assertEqual(validate_frame(frame(), target(), target(foreground=False)).code, "TARGET_BACKGROUND")


class BackendFailureTests(unittest.TestCase):
    def test_access_denied_hresult_has_safe_actionable_message(self):
        exc = OSError("secret-token-do-not-print")
        exc.winerror = -2147024891
        s = failure_status(target(), exc)
        self.assertEqual(s.code, "CAPTURE_ACCESS_DENIED")
        self.assertEqual(s.winerror, 0x80070005)
        self.assertNotIn("secret-token", s.message)
        self.assertIn("不会自动提权", s.message)

    def test_failed_backend_never_selects_desktop_fallback(self):
        backend = Mock(name="backend")
        backend.name = "wgc"
        backend.window_bound = True
        backend.capture.side_effect = PermissionError("do not echo me")
        probe = Mock()
        probe.inspect.return_value = target()
        session = SafeTargetCapture(backend, probe=probe)
        with self.assertRaises(CaptureFailure) as context:
            session.capture(42)
        self.assertEqual(context.exception.status.code, "CAPTURE_ACCESS_DENIED")
        backend.capture.assert_called_once()
        self.assertEqual(probe.inspect.call_count, 1)

    def test_unverified_preflight_does_not_call_backend(self):
        backend = Mock()
        backend.name, backend.window_bound = "mss", False
        probe = Mock()
        probe.inspect.return_value = target()
        with self.assertRaises(CaptureFailure):
            SafeTargetCapture(backend, probe=probe).capture(42)
        backend.capture.assert_not_called()

    def test_postflight_checks_actual_target_again(self):
        backend = Mock()
        backend.name, backend.window_bound = "wgc", True
        backend.capture.return_value = frame()
        probe = Mock()
        probe.inspect.side_effect = [target(), target(foreground=False)]
        with self.assertRaises(CaptureFailure) as context:
            SafeTargetCapture(backend, probe=probe).capture(42)
        self.assertEqual(context.exception.status.code, "TARGET_BACKGROUND")
        self.assertEqual(probe.inspect.call_count, 2)


if __name__ == "__main__":
    unittest.main()
