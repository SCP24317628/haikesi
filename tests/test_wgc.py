"""WGC safety/lifecycle tests plus an explicitly isolated own-window smoke test."""
from dataclasses import replace
import ctypes
from pathlib import Path
from types import SimpleNamespace
import os
import threading
import time

import numpy as np
import pytest

from haikesi.vision import wgc
from haikesi.vision.window import Rect


def target():
    return wgc._Target(123, 456, 789, "RCLIENT", "validated-client", Rect(-95, 35, 100, 60),
                       Rect(-100, 10, 110, 90), Rect(-98, 12, 106, 86))


class FakeBackend:
    instances = []
    def __init__(self, **kwargs):
        self.options = kwargs
        self.stopped = False
        self.handlers = {}
        self.__class__.instances.append(self)
    def event(self, function):
        self.handlers[function.__name__] = function
        return function
    def start_free_threaded(self):
        return self
    def stop(self):
        self.stopped = True
        self.handlers["on_closed"]()
    def emit(self, fill=25, alpha=255):
        image = np.full((90, 110, 4), fill, np.uint8)
        image[..., 3] = alpha
        self.handlers["on_frame_arrived"](SimpleNamespace(frame_buffer=image, timespan=int(time.monotonic()*10_000_000)), self)


@pytest.fixture
def backend(monkeypatch):
    import windows_capture
    FakeBackend.instances = []
    monkeypatch.setattr(wgc, "_query_target", lambda hwnd: target())
    monkeypatch.setattr(wgc, "_preflight", lambda hwnd: None)
    monkeypatch.setattr(windows_capture, "WindowsCapture", FakeBackend)
    return FakeBackend


def test_physical_crop_negative_origin():
    image = np.zeros((90, 110, 4), np.uint8)
    image[25:85, 5:105, :3] = 90
    cropped = wgc._crop(image, target())
    assert cropped.shape == (60, 100, 3) and np.all(cropped == 90)


@pytest.mark.parametrize("consent,status", [(4, "allowed"), (0, "denied_by_system"), (2, "denied_by_user")])
def test_borderless_request_reports_windows_decision_and_releases_all_references(consent, status):
    released = []
    def assign(pointer, value):
        pointer._obj.value = value
        return 0
    api = SimpleNamespace(WindowsCreateString=lambda name, n, out: assign(out, 1),
                          RoGetActivationFactory=lambda text, iid, out: assign(out, 2),
                          WindowsDeleteString=lambda text: released.append(text.value))
    def method(pointer, index, *args):
        if index == 2:
            return lambda this: released.append(this.value)
        def invoke(this, *values):
            if (this.value, index) == (2, 6):
                assert values[0] == 0  # Borderless, never Programmatic
            return assign(values[-1], {(2, 6): 3, (3, 0): 4, (4, 7): 1, (3, 8): consent}[this.value, index])
        return invoke
    assert wgc._request_borderless(api, lambda _: ctypes.c_int(), method) == status
    assert released == [4, 3, 2, 1]


def test_visible_frame_bounds_used_instead_of_invisible_resize_border():
    image = np.zeros((86, 106, 4), np.uint8)
    image[23:83, 3:103, :3] = 100
    assert np.all(wgc._crop(image, target()) == 100)


def test_unknown_dimensions_fail_without_scaling_or_desktop_fallback():
    with pytest.raises(wgc.CaptureError) as caught:
        wgc._crop(np.zeros((100, 100, 4), np.uint8), target())
    assert caught.value.code == "GEOMETRY_MISMATCH"


def test_only_window_backend_latest_frame_copied_and_closed(backend):
    capture = wgc.WindowCapture(123)
    assert capture.get() is None
    native = backend.instances[0]
    assert native.options["window_hwnd"] == 123 and "monitor_index" not in native.options
    assert native.options["draw_border"] is False
    assert native.options["cursor_capture"] is False and native.options["secondary_window"] is False
    native.emit(20)
    first = capture.get()
    assert first.rect == target().client and first.image.shape == (60, 100, 3)
    first.image[:] = 0
    assert np.all(capture.get().image == 20)
    native.emit(30)
    second = capture.get()
    assert second.sequence > first.sequence and np.all(second.image == 30)
    capture.close()
    capture.close()
    assert native.stopped
    with pytest.raises(wgc.CaptureError, match="已关闭"):
        capture.get()


def test_size_or_position_change_recreates_and_rejects_old_callback(backend, monkeypatch):
    capture = wgc.WindowCapture(123)
    capture.get()
    first = backend.instances[0]
    first.emit()
    generation = capture.get().generation
    monkeypatch.setattr(wgc, "_query_target", lambda hwnd: replace(target(), client=Rect(-85, 35, 100, 60),
                                                                 window=Rect(-90, 10, 110, 90), visible=None))
    assert capture.get() is None
    assert first.stopped and len(backend.instances) == 2
    assert backend.instances[-1].options["draw_border"] is False
    first.emit(150)
    assert capture.get() is None
    backend.instances[-1].emit(50)
    assert capture.get().generation > generation
    capture.close()


def test_pid_reuse_does_not_capture_replacement(backend, monkeypatch):
    capture = wgc.WindowCapture(123)
    capture.get()
    monkeypatch.setattr(wgc, "_query_target", lambda hwnd: replace(target(), created=999))
    with pytest.raises(wgc.CaptureError) as caught:
        capture.get()
    assert caught.value.code == "TARGET_CHANGED" and backend.instances[0].stopped
    capture.close()


def test_access_denied_has_hresult_and_never_instantiates_backend(backend, monkeypatch):
    def denied(hwnd):
        raise wgc.CaptureError("ACCESS_DENIED", "denied", 0x80070005)
    monkeypatch.setattr(wgc, "_preflight", denied)
    capture = wgc.WindowCapture(123)
    with pytest.raises(wgc.CaptureError) as caught:
        capture.get()
    assert caught.value.code == "ACCESS_DENIED" and caught.value.hresult == 0x80070005
    assert not backend.instances
    capture.close()


def test_native_error_does_not_echo_paths_or_secrets():
    error = wgc._native_error(Exception("0x80070005 user-private-location secret credential"))
    assert error.code == "ACCESS_DENIED"
    assert "secret" not in str(error) and "private" not in str(error)


def test_transparent_surface_never_becomes_game_frame(backend):
    capture = wgc.WindowCapture(123)
    capture.get()
    backend.instances[0].emit(alpha=0)
    with pytest.raises(wgc.CaptureError) as caught:
        capture.get()
    assert caught.value.code == "EMPTY_SURFACE"
    backend.instances[0].emit(alpha=255)
    assert capture.get() is not None
    capture.close()


def test_old_frame_not_returned_as_fresh(backend, monkeypatch):
    capture = wgc.WindowCapture(123, max_age=.5)
    capture.get()
    now = [100.0]
    monkeypatch.setattr(wgc.time, "monotonic", lambda: now[0])
    backend.instances[0].emit()
    assert capture.get().captured_at == 100.0
    now[0] += .6
    assert capture.get() is None
    capture.close()


def test_delayed_native_frame_is_not_timestamped_on_arrival(backend):
    capture = wgc.WindowCapture(123)
    capture.get()
    image = np.full((90, 110, 4), 255, np.uint8)
    backend.instances[0].handlers["on_frame_arrived"](
        SimpleNamespace(frame_buffer=image, timespan=int((time.monotonic()-3)*10_000_000)), None)
    with pytest.raises(wgc.CaptureError) as caught:
        capture.get()
    assert caught.value.code == "STALE_FRAME"
    capture.close()


def test_hidden_target_stops_native_capture(backend, monkeypatch):
    capture = wgc.WindowCapture(123)
    capture.get()
    def hidden(hwnd):
        raise wgc.CaptureError("TARGET_HIDDEN", "hidden")
    monkeypatch.setattr(wgc, "_query_target", hidden)
    with pytest.raises(wgc.CaptureError):
        capture.get()
    assert backend.instances[0].stopped
    capture.close()


def test_cross_thread_use_rejected(backend):
    capture = wgc.WindowCapture(123)
    errors = []
    def wrong_thread():
        try: capture.get()
        except wgc.CaptureError as error: errors.append(error.code)
    thread = threading.Thread(target=wrong_thread)
    thread.start(); thread.join()
    assert errors == ["WRONG_THREAD"]
    capture.close()


def test_executable_validation_rejects_spoofed_window(tmp_path):
    impostor = tmp_path / "LeagueClientUx.exe"
    impostor.write_bytes(b"fixture")
    with pytest.raises(wgc.CaptureError):
        wgc._validate_executable("RCLIENT", impostor)


@pytest.mark.skipif(os.name != "nt", reason="Native WGC requires Windows interactive desktop")
def test_actual_wgc_on_own_qt_window(monkeypatch, tmp_path):
    """Only this test allows its own process/window. No production bypass flag."""
    from PySide6.QtWidgets import QApplication, QWidget
    from PySide6.QtCore import Qt
    from haikesi.vision.window import client_rect, window_rect, _visible_rect
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.setWindowTitle("Haikesi WGC synthetic capture acceptance")
    window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    window.resize(320, 200)
    window.setStyleSheet("background:#19a5cc;")
    window.show()
    app.processEvents()
    hwnd = int(window.winId())
    def allow_test_target(handle):
        assert handle == hwnd  # specific window created by this test only
        rectangle, outer = client_rect(handle), window_rect(handle)
        if rectangle is None or outer is None:
            raise wgc.CaptureError("TARGET_HIDDEN", "test window unavailable")
        # Match the production probe. WGC can omit invisible DWM resize borders.
        visible = _visible_rect(ctypes.windll.dwmapi.DwmGetWindowAttribute, handle)
        return wgc._Target(handle, os.getpid(), 1, "own-test-only", "own-process", rectangle, outer, visible)
    monkeypatch.setattr(wgc, "_query_target", allow_test_target)
    capture = wgc.WindowCapture(hwnd)
    result = None
    try:
        for _ in range(30):
            app.processEvents()
            try:
                result = capture.get(timeout=.05)
            except wgc.CaptureError as error:
                if error.code in {"ACCESS_DENIED", "ITEM_UNAVAILABLE", "EMPTY_SURFACE"}:
                    pytest.skip("Native WGC environment unavailable: " + error.code + "; HRESULT=" + str(error.hresult))
                raise
            if result is not None:
                break
        if result is None:
            pytest.skip("Native WGC provided no frame on this desktop")
        # Qt sets a logical size. The captured client uses physical pixels.
        scale = window.devicePixelRatioF()
        assert window.width() == 320 and window.height() == 200
        assert result.rect == client_rect(hwnd)
        assert result.image.shape == (round(200 * scale), round(320 * scale), 3)
        median = np.median(result.image.reshape(-1, 3), axis=0)
        assert np.all(np.abs(median-np.array([204,165,25])) < 8)
    finally:
        capture.close()
        window.close()
        app.processEvents()
