"""Read-only capture preflight and fail-closed target-window frame validation.

This module does not capture pixels, elevate privileges or start services.  A
window-bound backend (WGC adapter) is injected into ``SafeTargetCapture``.  An
MSS/desktop rectangle can contain pixels from a lower window, even when the
target is foreground; therefore desktop pixels are never accepted as proof of
a target-window capture, and backend failures never trigger a desktop fallback.
"""
from __future__ import annotations

import ctypes
import math
import ntpath
import os
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Protocol

RectTuple = tuple[int, int, int, int]
EXPECTED = {
    "game": (frozenset({"league of legends.exe"}), frozenset({"RiotWindowClass"})),
    "client": (frozenset({"leagueclientux.exe", "leagueclientuxrender.exe"}), frozenset({"RCLIENT"})),
}
INTEGRITY_NAMES = {0: "不可信", 0x1000: "低", 0x2000: "普通", 0x2100: "普通增强", 0x3000: "高", 0x4000: "系统", 0x5000: "受保护"}


@dataclass(frozen=True)
class ProcessEvidence:
    pid: int
    executable: str | None = None
    integrity: int | None = None
    protection: int | None = None
    started: int | None = None
    identity_error: int | None = None
    integrity_error: int | None = None

    @property
    def name(self) -> str | None:
        return ntpath.basename(self.executable).casefold() if self.executable else None

    @property
    def protected(self) -> bool | None:
        if self.protection in (None, 0xFFFFFFFF):
            return None
        return self.protection != 0xFFFFFFFE  # PROTECTION_LEVEL_NONE


@dataclass(frozen=True)
class TargetEvidence:
    hwnd: int
    process: ProcessEvidence
    own_process: ProcessEvidence
    window_class: str = ""
    exists: bool = True
    visible: bool = True
    minimized: bool = False
    cloaked: bool = False
    foreground: bool = False
    rect: RectTuple | None = None
    monitors: tuple[RectTuple, ...] = ()
    affinity: int | None = None
    winerror: int | None = None
    dpi_awareness: int | None = None

    @property
    def identity(self) -> tuple:
        return (self.hwnd, self.process.pid, self.process.name, self.process.started, self.window_class, self.rect)


@dataclass(frozen=True)
class CaptureStatus:
    code: str
    allowed: bool
    message: str
    target: TargetEvidence | None = None
    warnings: tuple[str, ...] = ()
    winerror: int | None = None

    def safe_details(self) -> dict:
        """Safe for a local diagnostic UI: no command lines, paths or credentials."""
        out = {"code": self.code, "allowed": self.allowed, "message": self.message, "winerror": self.winerror,
               "warnings": list(self.warnings)}
        if self.target:
            t = self.target
            out.update(hwnd=t.hwnd, pid=t.process.pid, executable=t.process.name, window_class=t.window_class,
                       own_integrity=t.own_process.integrity, target_integrity=t.process.integrity,
                       target_protected=t.process.protected, rect=t.rect, monitors=t.monitors,
                       dpi_awareness=t.dpi_awareness)
        return out


class CaptureFailure(RuntimeError):
    def __init__(self, status: CaptureStatus):
        self.status = status
        super().__init__(status.message)


@dataclass(frozen=True)
class CapturedFrame:
    pixels: Any
    hwnd: int
    pid: int
    rect: RectTuple
    backend: str
    captured_at: float
    window_bound: bool
    process_started: int | None = None


class WindowBackend(Protocol):
    name: str
    window_bound: bool

    def capture(self, target: TargetEvidence) -> CapturedFrame:
        """Return BGR client-area pixels from the exact verified target HWND."""
        ...


def integrity_name(level: int | None) -> str:
    if level is None:
        return "未知"
    return INTEGRITY_NAMES.get(level, f"级别 {level}")


def _bounds(rect: RectTuple) -> tuple[int, int, int, int]:
    x, y, w, h = rect
    return x, y, x + w, y + h


def fully_on_monitors(rect: RectTuple, monitors: tuple[RectTuple, ...]) -> bool:
    """Cover the entire rectangle, including gaps in a multi-monitor desktop."""
    if len(rect) != 4 or rect[2] <= 0 or rect[3] <= 0 or not monitors:
        return False
    left, top, right, bottom = _bounds(rect)
    clipped = []
    xs = {left, right}
    for monitor in monitors:
        if len(monitor) != 4 or monitor[2] <= 0 or monitor[3] <= 0:
            continue
        l, t, r, b = _bounds(monitor)
        l, t, r, b = max(l, left), max(t, top), min(r, right), min(b, bottom)
        if l < r and t < b:
            clipped.append((l, t, r, b))
            xs.update((l, r))
    columns = sorted(xs)
    for l, r in zip(columns, columns[1:]):
        intervals = sorted((t, b) for ml, t, mr, b in clipped if ml <= l and mr >= r)
        covered = top
        for t, b in intervals:
            if t > covered:
                return False
            covered = max(covered, b)
        if covered < bottom:
            return False
    return True


def evaluate_target(target: TargetEvidence, kind: str = "game", backend: str = "wgc") -> CaptureStatus:
    """Interpret evidence without claiming an integrity difference proves a denial."""
    def status(code, message, allowed=False, warnings=(), error=None):
        return CaptureStatus(code, allowed, message, target, tuple(warnings), error)
    if kind not in EXPECTED:
        return status("UNSUPPORTED_TARGET", "未配置可验证的游戏窗口类型，已停止采集。")
    if not target.exists or not target.hwnd:
        return status("TARGET_CLOSED", "等待英雄联盟窗口；目标窗口已关闭或不存在。")
    if target.process.name is None:
        error = target.process.identity_error or target.winerror
        if error == 5:
            return status("TARGET_ACCESS_DENIED", "Windows 拒绝读取目标进程身份。请从游戏所在桌面会话启动助手，并检查两者权限是否一致；当前未确认是进程保护限制。", error=error)
        return status("TARGET_IDENTITY_UNKNOWN", "无法验证目标窗口的所属程序，已停止采集。请重新打开游戏与助手。", error=error)
    names, classes = EXPECTED[kind]
    if target.process.name not in names or target.window_class not in classes:
        return status("TARGET_MISMATCH", "目标不是预期的英雄联盟窗口，已丢弃画面；请重新选择正确窗口。")
    if target.minimized or not target.visible or target.cloaked:
        return status("TARGET_HIDDEN", "游戏窗口已最小化、隐藏或位于其他虚拟桌面，恢复可见后继续识别。")
    if not target.foreground:
        return status("TARGET_BACKGROUND", "游戏不在前台，采集和推荐浮层已暂停。")
    if not target.rect or target.rect[2] < 200 or target.rect[3] < 150:
        return status("TARGET_GEOMETRY_UNAVAILABLE", "无法定位游戏窗口。请先切回游戏，若仍无推荐，可尝试无边框或窗口化模式。", error=target.winerror)
    if target.dpi_awareness is not None and target.dpi_awareness != 2:
        return status("CAPTURE_DPI_UNAWARE", "当前采集进程未启用按显示器 DPI 感知，无法确认物理像素坐标。请通过助手正式入口启动后重试。")
    if target.rect[2] * target.rect[3] > 100_000_000 or not fully_on_monitors(target.rect, target.monitors):
        return status("TARGET_OUTSIDE_MONITORS", "游戏客户区未完整位于可见显示器范围内，请将窗口移回屏幕后重试。")
    if target.affinity in (0x1, 0x11):
        return status("TARGET_CAPTURE_EXCLUDED", "目标窗口设置了屏幕捕获限制，助手已停止采集；不会尝试绕过或改用桌面画面。")
    warnings = []
    own, other = target.own_process.integrity, target.process.integrity
    if own is None or other is None:
        warnings.append("无法读取完整权限级别；按窗口采集是否可用以实际返回结果为准。")
    elif own < other:
        warnings.append(f"助手为{integrity_name(own)}权限，目标为{integrity_name(other)}权限；若 Windows 拒绝捕获，请手动以一致权限重新启动，助手不会自动提权。")
    if target.process.protected:
        warnings.append("已确认目标进程启用了 Windows 进程保护；不会注入或修改其保护设置。")
    if backend.casefold() not in ("wgc", "windows_graphics_capture"):
        return status("DESKTOP_PIXELS_UNVERIFIED", "桌面矩形截图不能证明像素来自游戏，可能截到下层窗口；请使用按目标窗口绑定的采集方式。", warnings=warnings)
    return status("READY_WITH_DIAGNOSTIC" if warnings else "READY", "目标窗口身份已验证，可以尝试按窗口采集。", True, warnings)


def failure_status(target: TargetEvidence | None, exc: Exception) -> CaptureStatus:
    """Turn a backend failure into an actionable message, without echoing exceptions."""
    error = getattr(exc, "winerror", None)
    if error is None:
        error = getattr(exc, "hresult", None)
    if isinstance(error, int):
        error &= 0xFFFFFFFF
    if error in (5, 0x80070005) or isinstance(exc, PermissionError):
        difference = ""
        if target and target.own_process.integrity is not None and target.process.integrity is not None:
            difference = f"助手：{integrity_name(target.own_process.integrity)}权限；目标：{integrity_name(target.process.integrity)}权限。"
        return CaptureStatus("CAPTURE_ACCESS_DENIED", False,
                             "Windows 拒绝按窗口采集。" + difference + "请从同一桌面会话手动以一致权限重启后重试；不会自动提权或回退到桌面截图。", target, winerror=error)
    if isinstance(exc, TimeoutError):
        return CaptureStatus("CAPTURE_TIMEOUT", False, "按窗口采集未返回画面，请恢复游戏前台后重试；已停止识别，未回退到桌面截图。", target, winerror=error)
    return CaptureStatus("CAPTURE_BACKEND_FAILED", False, "按窗口采集失败，已停止识别；请重新打开助手与游戏，未改用其他窗口或桌面画面。", target, winerror=error)


def validate_frame(frame: CapturedFrame, before: TargetEvidence, after: TargetEvidence,
                   *, now: float | None = None, max_age: float = 2.0, kind="game") -> CaptureStatus:
    if not isinstance(frame, CapturedFrame):
        return CaptureStatus("FRAME_METADATA_MISSING", False, "采集后端未提供窗口身份与时间信息，画面已丢弃。", after)
    checked = evaluate_target(after, kind=kind, backend=frame.backend)
    if not checked.allowed:
        return checked
    if not frame.window_bound:
        return CaptureStatus("FRAME_SOURCE_UNVERIFIED", False, "截图没有绑定到目标窗口，已丢弃，不能用于识别或验收。", after)
    if before.identity != after.identity or frame.hwnd != after.hwnd or frame.pid != after.process.pid:
        return CaptureStatus("FRAME_TARGET_CHANGED", False, "采集过程中目标窗口或所属进程发生变化，已丢弃旧画面并等待重新绑定。", after)
    if frame.process_started is not None and frame.process_started != after.process.started:
        return CaptureStatus("FRAME_PROCESS_REPLACED", False, "窗口进程已重启，已丢弃上一进程的画面。", after)
    if tuple(frame.rect) != after.rect:
        return CaptureStatus("FRAME_GEOMETRY_MISMATCH", False, "采集画面与游戏客户区位置或大小不一致，已丢弃并等待重新定位。", after)
    shape = getattr(frame.pixels, "shape", ())
    if len(shape) != 3 or shape[2] != 3 or tuple(shape[:2]) != (after.rect[3], after.rect[2]):
        return CaptureStatus("FRAME_SIZE_MISMATCH", False, "按窗口采集的图像尺寸不匹配，已丢弃；不会将其他区域当作游戏。", after)
    try:
        age = (time.monotonic() if now is None else now) - frame.captured_at
    except (TypeError, ValueError):
        age = float("nan")
    if not math.isfinite(age) or age < 0 or age > max_age:
        return CaptureStatus("FRAME_STALE", False, "截图已过期，等待新的游戏画面；不会沿用旧卡片推荐。", after)
    # Identity validation does not claim the scene is correct gameplay. That
    # requires independently checking real in-game capture/recognition fixtures.
    return CaptureStatus("FRAME_READY", True, "已收到与目标窗口绑定的最新客户区画面。", after, checked.warnings)


class SafeTargetCapture:
    """One backend, one target.  No exception path selects MSS or another HWND."""
    def __init__(self, backend: WindowBackend, *, probe=None, max_age=2.0):
        self.backend = backend
        self.probe = probe or Win32Probe()
        self.max_age = max_age
        self.last_status = CaptureStatus("WAITING", False, "等待验证游戏窗口。")

    def capture(self, hwnd: int, *, kind="game", companions=()) -> CapturedFrame:
        before = self.probe.inspect(hwnd, companions=companions)
        status = evaluate_target(before, kind, self.backend.name)
        if status.allowed and not self.backend.window_bound:
            status = CaptureStatus("BACKEND_NOT_WINDOW_BOUND", False, "采集后端未绑定游戏窗口，已停止识别。", before)
        self.last_status = status
        if not status.allowed:
            raise CaptureFailure(status)
        try:
            frame = self.backend.capture(before)
        except CaptureFailure as exc:
            self.last_status = exc.status
            raise
        except Exception as exc:
            self.last_status = failure_status(before, exc)
            raise CaptureFailure(self.last_status) from None
        after = self.probe.inspect(hwnd, companions=companions)
        status = validate_frame(frame, before, after, max_age=self.max_age, kind=kind)
        self.last_status = status
        if not status.allowed:
            raise CaptureFailure(status)
        return frame


class Win32Probe:
    """Queries window/process metadata only; no process writes or screenshot calls."""
    def __init__(self):
        self.available = os.name == "nt"
        if not self.available:
            return
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        H, P, D, B = wintypes.HANDLE, ctypes.POINTER, wintypes.DWORD, wintypes.BOOL
        signatures = {
            self.kernel: {
                "OpenProcess": ((D, B, D), H), "CloseHandle": ((H,), B),
                "GetCurrentProcess": ((), H), "GetCurrentProcessId": ((), D),
                "QueryFullProcessImageNameW": ((H, D, wintypes.LPWSTR, P(D)), B),
                "GetProcessTimes": ((H, P(wintypes.FILETIME), P(wintypes.FILETIME), P(wintypes.FILETIME), P(wintypes.FILETIME)), B),
            },
            self.advapi: {
                "OpenProcessToken": ((H, D, P(H)), B),
                "GetTokenInformation": ((H, ctypes.c_int, ctypes.c_void_p, D, P(D)), B),
                "GetSidSubAuthorityCount": ((ctypes.c_void_p,), P(ctypes.c_ubyte)),
                "GetSidSubAuthority": ((ctypes.c_void_p, D), P(D)),
            },
            self.user: {
                "IsWindow": ((wintypes.HWND,), B), "IsIconic": ((wintypes.HWND,), B),
                "IsWindowVisible": ((wintypes.HWND,), B), "GetForegroundWindow": ((), wintypes.HWND),
                "GetClassNameW": ((wintypes.HWND, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int),
                "GetWindowThreadProcessId": ((wintypes.HWND, P(D)), D),
                "GetClientRect": ((wintypes.HWND, P(wintypes.RECT)), B),
                "ClientToScreen": ((wintypes.HWND, P(wintypes.POINT)), B),
                "GetWindowDisplayAffinity": ((wintypes.HWND, P(D)), B),
            },
        }
        for library, functions in signatures.items():
            for name, (args, result) in functions.items():
                function = getattr(library, name)
                function.argtypes, function.restype = args, result

    def _integrity(self, process) -> tuple[int | None, int | None]:
        token = wintypes.HANDLE()
        if not self.advapi.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
            return None, ctypes.get_last_error()
        try:
            size = wintypes.DWORD()
            self.advapi.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
            if not size.value or size.value > 65536:
                return None, ctypes.get_last_error()
            buffer = ctypes.create_string_buffer(size.value)
            if not self.advapi.GetTokenInformation(token, 25, buffer, size, ctypes.byref(size)):
                return None, ctypes.get_last_error()
            # TOKEN_MANDATORY_LABEL begins with SID_AND_ATTRIBUTES; its first
            # member is the pointer-width SID pointer, not a 32-bit integer.
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            count = self.advapi.GetSidSubAuthorityCount(sid)
            if not count or not count[0]:
                return None, None
            rid = self.advapi.GetSidSubAuthority(sid, count[0] - 1)
            return (int(rid[0]), None) if rid else (None, None)
        finally:
            self.kernel.CloseHandle(token)

    def process(self, pid: int) -> ProcessEvidence:
        if not self.available:
            return ProcessEvidence(pid, identity_error=50)
        handle = self.kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ProcessEvidence(pid, identity_error=ctypes.get_last_error())
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            ok = self.kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
            executable, identity_error = (buffer.value, None) if ok else (None, ctypes.get_last_error())
            integrity, integrity_error = self._integrity(handle)
            created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
            started = None
            if self.kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
                started = (created.dwHighDateTime << 32) | created.dwLowDateTime
            protection = None
            try:
                query = self.kernel.GetProcessInformation
                query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
                query.restype = wintypes.BOOL
                value = wintypes.DWORD(0xFFFFFFFF)
                if query(handle, 7, ctypes.byref(value), ctypes.sizeof(value)):
                    protection = value.value
            except AttributeError:
                pass
            return ProcessEvidence(pid, executable, integrity, protection, started, identity_error, integrity_error)
        finally:
            self.kernel.CloseHandle(handle)

    def monitors(self) -> tuple[RectTuple, ...]:
        if not self.available:
            return ()
        found = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                          ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
        def record(_monitor, _dc, ptr, _data):
            r = ptr.contents
            found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
            return True
        callback = callback_type(record)
        function = self.user.EnumDisplayMonitors
        function.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), callback_type, wintypes.LPARAM)
        function.restype = wintypes.BOOL
        if not function(None, None, callback, 0):
            return ()
        return tuple(found)

    def inspect(self, hwnd: int, *, companions=()) -> TargetEvidence:
        own = self.process(os.getpid())
        if not self.available or not hwnd or not self.user.IsWindow(hwnd):
            return TargetEvidence(hwnd, ProcessEvidence(0), own, exists=False)
        pid = wintypes.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process = self.process(pid.value)
        name = ctypes.create_unicode_buffer(256)
        self.user.GetClassNameW(hwnd, name, len(name))
        rect, error = None, None
        client = wintypes.RECT()
        point = wintypes.POINT()
        if self.user.GetClientRect(hwnd, ctypes.byref(client)) and self.user.ClientToScreen(hwnd, ctypes.byref(point)):
            rect = (point.x, point.y, client.right - client.left, client.bottom - client.top)
        else:
            error = ctypes.get_last_error()
        foreground = int(self.user.GetForegroundWindow() or 0)
        allowed_companion = False
        if foreground in companions:
            companion_pid = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(foreground, ctypes.byref(companion_pid))
            allowed_companion = companion_pid.value == os.getpid()
        affinity = wintypes.DWORD()
        affinity_value = affinity.value if self.user.GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity)) else None
        cloaked = False
        try:
            dwm = ctypes.WinDLL("dwmapi", use_last_error=True).DwmGetWindowAttribute
            dwm.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
            dwm.restype = ctypes.c_long
            value = wintypes.DWORD()
            if dwm(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                cloaked = bool(value.value)
        except (OSError, AttributeError):
            pass
        awareness = None
        try:
            get_context = self.user.GetThreadDpiAwarenessContext
            get_context.argtypes, get_context.restype = (), ctypes.c_void_p
            get_awareness = self.user.GetAwarenessFromDpiAwarenessContext
            get_awareness.argtypes, get_awareness.restype = (ctypes.c_void_p,), ctypes.c_int
            value = get_awareness(get_context())
            if value in (0, 1, 2):
                awareness = value
        except AttributeError:
            pass
        return TargetEvidence(hwnd, process, own, name.value, visible=bool(self.user.IsWindowVisible(hwnd)),
                              minimized=bool(self.user.IsIconic(hwnd)), cloaked=cloaked,
                              foreground=foreground == hwnd or allowed_companion, rect=rect,
                              monitors=self.monitors(), affinity=affinity_value, winerror=error,
                              dpi_awareness=awareness)


def inspect_target(hwnd: int, *, kind="game", backend="wgc", companions=(), probe=None) -> CaptureStatus:
    probe = probe or Win32Probe()
    return evaluate_target(probe.inspect(hwnd, companions=companions), kind, backend)
