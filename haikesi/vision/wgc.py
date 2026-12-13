"""Window-only Windows Graphics Capture; no desktop or network fallback.

The owning thread calls get/close. The native callback copies only the latest
frame; no captures are persisted. Window identity and physical geometry are
validated before a session starts and before a result is returned.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import threading
import time

import numpy as np

from .window import Rect

# Request borderless WGC for each new session. Windows decides whether to allow it.
DRAW_CAPTURE_BORDER = False
_borderless_status = None
_access_lock = threading.Lock()


def borderless_status() -> str:
    return _borderless_status or "not_requested"


def _request_borderless(api, guid, method) -> str:
    """WinRT GraphicsCaptureAccess.RequestAccessAsync(Borderless), once per process.

    Windows owns consent. An unavailable capability must not break OCR or cause
    repeated consent requests when the user switches back to the game.
    """
    name = "Windows.Graphics.Capture.GraphicsCaptureAccess"
    text, factory, operation, info = (ctypes.c_void_p() for _ in range(4))
    try:
        if api.WindowsCreateString(name, len(name), ctypes.byref(text)) < 0:
            return "unavailable"
        iid = guid("743ed370-06ec-5040-a58a-901f0f757095")
        if api.RoGetActivationFactory(text, ctypes.byref(iid), ctypes.byref(factory)) < 0:
            return "unavailable"
        out = ctypes.POINTER(ctypes.c_void_p)
        if method(factory, 6, ctypes.c_int, out)(factory, 0, ctypes.byref(operation)) < 0:
            return "request_failed"
        # IAsyncInfo exposes status. GetResults belongs to the typed operation.
        iid = guid("00000036-0000-0000-c000-000000000046")
        if method(operation, 0, ctypes.c_void_p, out)(operation, ctypes.byref(iid), ctypes.byref(info)) < 0:
            return "unavailable"
        state = ctypes.c_int()
        deadline = time.monotonic() + 1.5
        while method(info, 7, ctypes.POINTER(ctypes.c_int))(info, ctypes.byref(state)) >= 0:
            if state.value == 1:
                result = ctypes.c_int()
                if method(operation, 8, ctypes.POINTER(ctypes.c_int))(operation, ctypes.byref(result)) >= 0:
                    return {0: "denied_by_system", 1: "not_declared", 2: "denied_by_user",
                            3: "prompt_required", 4: "allowed"}.get(result.value, "unknown")
                break
            if state.value != 0:
                break
            if time.monotonic() >= deadline:
                return "pending"
            time.sleep(.01)
        return "request_failed"
    finally:
        for pointer in (info, operation, factory):
            if pointer.value:
                method(pointer, 2)(pointer)
        if text.value:
            api.WindowsDeleteString(text)


class CaptureError(RuntimeError):
    def __init__(self, code: str, message: str, hresult: int | None = None):
        super().__init__(message)
        self.code, self.message, self.hresult = code, message, hresult


@dataclass(frozen=True)
class CapturedFrame:
    image: np.ndarray
    rect: Rect
    captured_at: float
    sequence: int
    generation: int


@dataclass(frozen=True)
class _Target:
    hwnd: int
    pid: int
    created: int
    class_name: str
    executable: str
    client: Rect
    window: Rect
    visible: Rect | None

    @property
    def identity(self):
        return self.hwnd, self.pid, self.created, self.class_name, self.executable

    @property
    def geometry(self):
        return self.client, self.window, self.visible


def _native_error(error: Exception) -> CaptureError:
    # Do not propagate third-party exception strings into logs/UI. Extract only
    # the numeric HRESULT, which never contains a path, token or image content.
    text = str(error)
    match = re.search(r"0x([0-9a-fA-F]{8})", text)
    code = int(match.group(1), 16) if match else None
    if code == 0x80070005 or "access is denied" in text.lower() or "access denied" in text.lower():
        return CaptureError("ACCESS_DENIED", "Windows 拒绝捕获此窗口，请检查助手与游戏的权限级别。", 0x80070005)
    if "graphicscaptureitem" in text.lower():
        return CaptureError("ITEM_UNAVAILABLE", "Windows 无法创建目标窗口捕获对象。", code)
    return CaptureError("BACKEND_FAILED", "Windows 窗口捕获启动或运行失败。", code)


def _query_target(hwnd: int) -> _Target:
    if os.name != "nt":
        raise CaptureError("UNSUPPORTED", "Windows 窗口捕获仅支持 Windows。")
    if not isinstance(hwnd, int) or hwnd <= 0:
        raise CaptureError("INVALID_TARGET", "游戏窗口无效。")
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
    user.IsWindow.argtypes = user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [w.HWND]
    user.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
    user.GetWindowRect.argtypes = user.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
    user.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
    if not user.IsWindow(hwnd):
        raise CaptureError("TARGET_CLOSED", "游戏窗口已关闭。")
    if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
        raise CaptureError("TARGET_HIDDEN", "游戏窗口不可见或已最小化。")
    class_name = ctypes.create_unicode_buffer(256)
    user.GetClassNameW(hwnd, class_name, len(class_name))
    if class_name.value not in {"RiotWindowClass", "RCLIENT"}:
        raise CaptureError("INVALID_TARGET", "仅允许捕获已验证的英雄联盟窗口。")
    pid = w.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    if not handle:
        raise CaptureError("ACCESS_DENIED", "无法验证游戏进程的可执行文件路径。", 0x80070005)
    try:
        path = ctypes.create_unicode_buffer(32768)
        length = w.DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
            raise CaptureError("ACCESS_DENIED", "无法验证游戏进程的可执行文件路径。", 0x80070005)
        exe = Path(path.value)
        _validate_executable(class_name.value, exe)
        times = [w.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            raise CaptureError("INVALID_TARGET", "无法验证游戏进程身份。")
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)
    previous = user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        client, window, visible = w.RECT(), w.RECT(), w.RECT()
        point = w.POINT()
        if not (user.GetClientRect(hwnd, ctypes.byref(client)) and user.ClientToScreen(hwnd, ctypes.byref(point))
                and user.GetWindowRect(hwnd, ctypes.byref(window))):
            raise CaptureError("GEOMETRY_UNAVAILABLE", "无法读取游戏窗口坐标。")
        visible_ok = dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(visible), ctypes.sizeof(visible)) == 0
        client_rect = Rect(point.x, point.y, client.right-client.left, client.bottom-client.top)
        window_rect = Rect(window.left, window.top, window.right-window.left, window.bottom-window.top)
        visible_rect = Rect(visible.left, visible.top, visible.right-visible.left, visible.bottom-visible.top) if visible_ok else None
    finally:
        if previous:
            user.SetThreadDpiAwarenessContext(previous)
    if min(client_rect.width, client_rect.height) <= 0:
        raise CaptureError("GEOMETRY_UNAVAILABLE", "游戏客户区为空。")
    return _Target(hwnd, pid.value, created, class_name.value, os.path.normcase(str(exe.resolve())),
                   client_rect, window_rect, visible_rect)


def _validate_executable(class_name: str, exe: Path) -> None:
    if class_name == "RiotWindowClass":
        valid = exe.name.lower() == "league of legends.exe" and exe.is_file() and exe.parent.name.lower() == "game"
    else:
        valid = (exe.name.lower() == "leagueclientux.exe" and exe.is_file()
                 and ((exe.parent.parent / "Game/League of Legends.exe").is_file()
                      or (exe.parent / "Game/League of Legends.exe").is_file()))
    if not valid:
        raise CaptureError("INVALID_TARGET", "窗口所属进程不是已验证的英雄联盟安装。")


def _crop(frame: np.ndarray, target: _Target) -> np.ndarray:
    height, width = frame.shape[:2]
    candidates = [bounds for bounds in (target.visible, target.window, target.client)
                  if bounds is not None and (bounds.width, bounds.height) == (width, height)]
    for bounds in candidates:
        x, y = target.client.left-bounds.left, target.client.top-bounds.top
        if 0 <= x and 0 <= y and x+target.client.width <= width and y+target.client.height <= height:
            return np.ascontiguousarray(frame[y:y+target.client.height, x:x+target.client.width, :3])
    raise CaptureError("GEOMETRY_MISMATCH", "捕获帧尺寸与当前客户区不一致，等待窗口稳定。")


def _preflight(hwnd: int) -> None:
    """Check the target and request optional access on an MTA thread."""
    if threading.current_thread() is not threading.main_thread():
        return _check_item(hwnd)
    # Qt's main thread is STA. Waiting for a WinRT operation on it can
    # prevent completion. The live capture loop already owns an MTA thread.
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="wgc-check") as pool:
        pool.submit(_check_item, hwnd).result()


def _check_item(hwnd: int) -> None:
    """Preserve the actual HRESULT hidden by windows-capture's generic error."""
    global _borderless_status
    import uuid
    class Guid(ctypes.Structure):
        _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte*8)]
    def guid(text):
        return Guid.from_buffer_copy(uuid.UUID(text).bytes_le)
    def method(pointer, index, *args):
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *args)(table[index])
    api = ctypes.WinDLL("combase")
    api.RoInitialize.argtypes, api.RoInitialize.restype = [w.DWORD], ctypes.c_long
    api.WindowsCreateString.argtypes = [w.LPCWSTR, w.UINT, ctypes.POINTER(ctypes.c_void_p)]
    api.RoGetActivationFactory.argtypes = [ctypes.c_void_p, ctypes.POINTER(Guid), ctypes.POINTER(ctypes.c_void_p)]
    api.RoGetActivationFactory.restype = ctypes.c_long
    api.WindowsDeleteString.argtypes = [ctypes.c_void_p]
    initialized = api.RoInitialize(1)
    text, factory, item = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        name = "Windows.Graphics.Capture.GraphicsCaptureItem"
        api.WindowsCreateString(name, len(name), ctypes.byref(text))
        interop, iid = guid("3628e81b-3cac-4c60-b7f4-23ce0e0c3356"), guid("79c3f95b-31f7-4ec2-a464-632ef5d30760")
        code = api.RoGetActivationFactory(text, ctypes.byref(interop), ctypes.byref(factory))
        if code >= 0:
            code = method(factory, 3, w.HWND, ctypes.POINTER(Guid), ctypes.POINTER(ctypes.c_void_p))(
                factory, hwnd, ctypes.byref(iid), ctypes.byref(item))
        if code < 0:
            unsigned = code & 0xffffffff
            if unsigned == 0x80070005:
                raise CaptureError("ACCESS_DENIED", "Windows 拒绝捕获此窗口，请检查助手与游戏的权限级别。", unsigned)
            raise CaptureError("ITEM_UNAVAILABLE", "Windows 无法创建目标窗口捕获对象。", unsigned)
        with _access_lock:
            if _borderless_status is None and not DRAW_CAPTURE_BORDER:
                _borderless_status = _request_borderless(api, guid, method)
    finally:
        if item.value: method(item, 2)(item)
        if factory.value: method(factory, 2)(factory)
        if text.value: api.WindowsDeleteString(text)
        if initialized >= 0: api.RoUninitialize()


class WindowCapture:
    def __init__(self, hwnd: int, max_age: float = .5):
        if not math.isfinite(max_age) or not 0 < max_age <= 2:
            raise ValueError("max_age must be between zero and two seconds")
        self.hwnd, self.max_age = hwnd, max_age
        self._owner = threading.get_ident()
        self._condition = threading.Condition()
        self._capture = self._control = self._target = None
        self._frame = self._error = None
        self._generation = self._sequence = 0
        self._closed = False

    def _check_owner(self):
        if threading.get_ident() != self._owner:
            raise CaptureError("WRONG_THREAD", "捕获会话必须由创建它的线程调用。")
        if self._closed:
            raise CaptureError("CLOSED", "捕获会话已关闭。")

    def _stop(self):
        with self._condition:
            self._generation += 1
            self._frame = None
            control, self._control = self._control, None
            self._capture = None
        if control is not None:
            try:
                control.stop()
            except Exception as error:
                raise _native_error(error) from None

    def close(self):
        if self._closed:
            return
        self._check_owner()
        try:
            self._stop()
        finally:
            self._closed = True

    def __enter__(self): return self
    def __exit__(self, *_): self.close()

    def _start(self, target: _Target):
        self._stop()
        _preflight(self.hwnd)
        from windows_capture import WindowsCapture
        generation = self._generation
        self._target, self._error = target, None
        capture = WindowsCapture(window_hwnd=self.hwnd, cursor_capture=False, draw_border=DRAW_CAPTURE_BORDER,
                                 secondary_window=False, minimum_update_interval=50)
        @capture.event
        def on_frame_arrived(frame, control):
            try:
                now = time.monotonic()
                # WGC SystemRelativeTime is a QPC-based TimeSpan (100 ns). Do
                # not turn delayed delivery into a newly captured frame.
                source_time = float(frame.timespan) / 10_000_000
                if not math.isfinite(source_time) or not -0.05 <= now-source_time <= 2.0:
                    raise CaptureError("STALE_FRAME", "捕获帧已过期，等待新的游戏画面。")
                image = np.asarray(frame.frame_buffer)
                if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 4 or image.size == 0:
                    raise CaptureError("INVALID_FRAME", "Windows 返回了无效捕获帧。")
                # A transparent surface must never be mistaken for the game.
                if not np.any(image[..., 3]):
                    raise CaptureError("EMPTY_SURFACE", "窗口捕获表面为空，尚未获得游戏画面。")
                cropped = _crop(image, target)
                with self._condition:
                    if generation != self._generation or self._closed:
                        return
                    self._sequence += 1
                    self._frame = CapturedFrame(cropped, target.client, min(now, source_time), self._sequence, generation)
                    self._error = None
                    self._condition.notify_all()
            except Exception as error:
                with self._condition:
                    if generation == self._generation:
                        self._error = error if isinstance(error, CaptureError) else _native_error(error)
                        self._frame = None
                        self._condition.notify_all()
        @capture.event
        def on_closed():
            with self._condition:
                if generation == self._generation and not self._closed:
                    self._error = CaptureError("TARGET_CLOSED", "游戏窗口捕获会话已结束。")
                    self._frame = None
                    self._condition.notify_all()
        try:
            self._capture = capture
            self._control = capture.start_free_threaded()
        except Exception as error:
            self._capture = None
            raise _native_error(error) from None

    def _inspect(self) -> _Target:
        return _query_target(self.hwnd)

    def get(self, timeout: float = 0.0) -> CapturedFrame | None:
        self._check_owner()
        if not math.isfinite(timeout) or not 0 <= timeout <= 2:
            raise ValueError("timeout must be between zero and two seconds")
        try:
            target = self._inspect()
        except CaptureError:
            self._stop()
            raise
        if self._target is not None and target.identity != self._target.identity:
            self._stop()
            raise CaptureError("TARGET_CHANGED", "窗口所属游戏进程已改变，请重新建立捕获。")
        if self._control is None or target.geometry != self._target.geometry:
            self._start(target)
        deadline = time.monotonic()+timeout
        with self._condition:
            while True:
                if self._error is not None:
                    raise self._error
                now = time.monotonic()
                frame = self._frame
                if frame is not None and 0 <= now-frame.captured_at <= self.max_age:
                    break
                remaining = deadline-now
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)
        try:
            current = self._inspect()
        except CaptureError:
            self._stop()
            raise
        if current.identity != target.identity or current.geometry != target.geometry:
            self._stop()
            return None
        return CapturedFrame(frame.image.copy(), frame.rect, frame.captured_at, frame.sequence, frame.generation)
