"""One conditional Windows clipboard lease for a single channel and report type.

Call current() immediately before paste and restore() on every exit path.
The previous plain text stays in movable memory, never in a Python string.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import os
import sys

from .report_lines import valid_match_line, valid_opponent_line


_UNICODE = 13
_TEXT_FORMATS = {1, 7, _UNICODE}  # CF_TEXT, CF_OEMTEXT, CF_UNICODETEXT
_LOCALE = 16
_MAX_BYTES = 1024 * 1024
_RESTORED = b"Haikesi-restored\x00"
_EXCLUDE = "ExcludeClipboardContentFromMonitorProcessing"


class _Win32:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.mem = ctypes.WinDLL("kernel32", use_last_error=True)
        h, w, b, u = wintypes.HANDLE, wintypes.HWND, wintypes.BOOL, wintypes.UINT
        for lib, name, result, args in (
            (self.user, "GetWindowThreadProcessId", wintypes.DWORD, [w, ctypes.POINTER(wintypes.DWORD)]),
            (self.user, "RegisterClipboardFormatW", u, [wintypes.LPCWSTR]),
            (self.user, "OpenClipboard", b, [w]),
            (self.user, "CloseClipboard", b, []),
            (self.user, "EmptyClipboard", b, []),
            (self.user, "EnumClipboardFormats", u, [u]),
            (self.user, "GetClipboardOwner", w, []),
            (self.user, "GetClipboardSequenceNumber", wintypes.DWORD, []),
            (self.user, "GetClipboardData", h, [u]),
            (self.user, "SetClipboardData", h, [u, h]),
            (self.mem, "GlobalAlloc", h, [u, ctypes.c_size_t]),
            (self.mem, "GlobalSize", ctypes.c_size_t, [h]),
            (self.mem, "GlobalLock", ctypes.c_void_p, [h]),
            (self.mem, "GlobalUnlock", b, [h]),
            (self.mem, "GlobalFree", h, [h]),
        ):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result
        # Windows excludes every format in the transaction from history and cloud sync.
        self.exclude = self.user.RegisterClipboardFormatW(_EXCLUDE)

    def formats(self):
        seen, fmt = set(), 0
        while True:
            ctypes.set_last_error(0)
            fmt = self.user.EnumClipboardFormats(fmt)
            if not fmt:
                if ctypes.get_last_error():
                    raise OSError
                return seen
            if fmt in seen or fmt not in _TEXT_FORMATS | {_LOCALE, self.exclude}:
                raise OSError
            seen.add(fmt)


@contextmanager
def _locked(api, handle):
    size = api.mem.GlobalSize(handle) if handle else 0
    ptr = api.mem.GlobalLock(handle) if 0 < size <= _MAX_BYTES else None
    if not ptr:
        raise OSError
    try:
        yield ptr, size
    finally:
        api.mem.GlobalUnlock(handle)


class _Block:
    """Release and clear our allocations, never a handle transferred to Windows."""
    def __init__(self, api, source, size):
        self.api = api
        self.handle = None
        self.handle = api.mem.GlobalAlloc(0x42, size)  # GMEM_MOVEABLE | GMEM_ZEROINIT
        with _locked(api, self.handle) as (ptr, allocated):
            if allocated < size:
                raise OSError
            ctypes.memmove(ptr, source, size)

    def publish(self, fmt):
        if not self.handle or not self.api.user.SetClipboardData(fmt, self.handle):
            return False
        self.handle = None
        return True

    def clear(self):
        if self.handle:
            handle, self.handle = self.handle, None
            try:
                with _locked(self.api, handle) as (ptr, size):
                    ctypes.memset(ptr, 0, size)
            except OSError:
                pass
            self.api.mem.GlobalFree(handle)

    def __del__(self):
        self.clear()


def _matches(api, fmt, expected):
    with _locked(api, api.user.GetClipboardData(fmt)) as (ptr, size):
        return size >= len(expected) and ctypes.string_at(ptr, len(expected)) == expected


def _backup(api, owner):
    formats = api.formats()
    if not formats:
        return None
    if not formats & _TEXT_FORMATS:
        raise OSError
    if api.exclude in formats and (api.user.GetClipboardOwner() != owner
                                   or not _matches(api, api.exclude, _RESTORED)):
        # Also rejects nesting a second lease over a pending report.
        raise OSError
    # Let Windows convert plain ANSI/OEM text using the source locale.
    with _locked(api, api.user.GetClipboardData(_UNICODE)) as (ptr, size):
        for i, unit in enumerate((ctypes.c_uint16 * (size // 2)).from_address(ptr)):
            if not unit:
                return _Block(api, ptr, 2 * (i + 1))
    raise OSError  # No terminator in the allocation. Leave it untouched.


class _Lease:
    def __init__(self, api, owner, body, validator):
        self._api, self._owner, self._body = api, owner, body
        self._validator = validator
        self._tag = os.urandom(16)
        self._sequence = None
        self._saved = self._privacy = None
        self._pending_text = False
        self._recovery_only = False

    def _ours(self):
        user = self._api.user
        if user.GetClipboardOwner() != self._owner or user.GetClipboardSequenceNumber() != self._sequence:
            return False
        if self._pending_text or self._recovery_only:
            formats = self._api.formats()
            if not formats:
                return True
            if formats == {self._api.exclude}:
                tag = _RESTORED if self._pending_text else self._tag
                return _matches(self._api, self._api.exclude, tag)
            if self._pending_text:
                return False
        return (_matches(self._api, self._api.exclude, self._tag)
                and _matches(self._api, _UNICODE, self._body))

    def current(self):
        if (self._recovery_only or self._pending_text or not self._sequence
                or not self._api.user.OpenClipboard(self._owner)):
            return False
        try:
            return self._ours()
        except OSError:
            return False
        finally:
            self._api.user.CloseClipboard()

    def replace(self, command: str) -> bool:
        """A multi-line lease must stay with its original channel and report type."""
        if (self._validator not in (valid_match_line, valid_opponent_line)
                or _command_validator(command) is not self._validator
                or self._recovery_only or self._pending_text
                or not self._sequence or not self._api.user.OpenClipboard(self._owner)):
            return False
        user = self._api.user
        try:
            if not self._ours():
                return False
            body = command.encode("utf-16-le") + b"\0\0"
            marker = _Block(self._api, self._tag, len(self._tag))
            report = _Block(self._api, body, len(body))
            if user.GetClipboardSequenceNumber() != self._sequence or not user.EmptyClipboard():
                return False
            # After clearing, any partial publication belongs to this lease.
            # A failed replacement must never be pasted, even on the next tick.
            self._recovery_only = True
            self._body = body
            try:
                published = marker.publish(self._api.exclude) and report.publish(_UNICODE)
            finally:
                self._sequence = user.GetClipboardSequenceNumber()
            if not published or not self._sequence:
                return False
            self._recovery_only = False
            return True
        except (OSError, MemoryError, OverflowError):
            return False
        finally:
            user.CloseClipboard()

    def _put_back(self):
        user = self._api.user
        if not self._pending_text:
            if not user.EmptyClipboard():
                return False
            if self._saved is None:
                return True
            self._pending_text = True
        protected = not self._privacy.handle or self._privacy.publish(self._api.exclude)
        if protected and self._saved.publish(_UNICODE):
            return True
        # Retry only against this precise incomplete restoration, never a new copy.
        self._sequence = user.GetClipboardSequenceNumber()
        return False

    def restore(self):
        """Return False for a transient failure. A newer user copy is final."""
        if self._sequence is None:
            return True
        user = self._api.user
        if not user.OpenClipboard(self._owner):
            return False
        try:
            if self._ours() and not self._put_back():
                return False
            self._sequence = None
            if self._saved is not None:
                self._saved.clear()
                self._privacy.clear()
            return True
        except OSError:
            return False
        finally:
            user.CloseClipboard()


def _command_validator(command):
    """Check the body budget separately from the mandatory channel prefix."""
    if not isinstance(command, str):
        return None
    if command.startswith("/all "):
        return valid_opponent_line if valid_opponent_line(command[5:]) else None
    if not command.startswith("/team "):
        return None
    line = command[6:]
    if (not 1 <= len(line) <= 120 or not line.isprintable() or line.startswith("/")
            or len(line.encode("utf-16-le")) > 240 or len(line.encode("utf-8")) > 235):
        return None
    if valid_match_line(line):
        return valid_match_line
    from .coach import valid_coach_line

    if valid_coach_line(line):
        return valid_coach_line
    return None


def open_report(owner_hwnd: int, command: str):
    """Return a temporary lease or None. The owner must be our own stable HWND."""
    validator = _command_validator(command)
    if (sys.platform != "win32" or type(owner_hwnd) is not int or owner_hwnd <= 0
            or validator is None):
        return None
    try:
        api = _Win32()
        user, pid = api.user, wintypes.DWORD()
        if (not api.exclude or not user.GetWindowThreadProcessId(owner_hwnd, ctypes.byref(pid))
                or pid.value != os.getpid() or not user.OpenClipboard(owner_hwnd)):
            return None
        try:
            original_sequence = user.GetClipboardSequenceNumber()
            if not original_sequence:
                return None
            body = command.encode("utf-16-le") + b"\0\0"
            lease = _Lease(api, owner_hwnd, body, validator)
            lease._saved = _backup(api, owner_hwnd)
            if lease._saved is not None:
                lease._privacy = _Block(api, _RESTORED, len(_RESTORED))
            marker = _Block(api, lease._tag, len(lease._tag))
            report = _Block(api, body, len(body))
            # All allocations precede the first mutation. Roll back under the same lock.
            if user.GetClipboardSequenceNumber() != original_sequence or not user.EmptyClipboard():
                return None
            if marker.publish(api.exclude) and report.publish(_UNICODE):
                lease._sequence = user.GetClipboardSequenceNumber()
                if lease._sequence:
                    return lease
            if lease._put_back() or lease._put_back():
                return None
            # Keep the only backup alive even if Windows also refused our rollback.
            # current() always fails for this lease. Only restore() can proceed.
            lease._recovery_only = True
            lease._sequence = user.GetClipboardSequenceNumber()
            return lease
        finally:
            user.CloseClipboard()
    except (OSError, MemoryError, OverflowError):
        return None
