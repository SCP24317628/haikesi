"""One in-game team report. Check the game before each input and never resend."""
from __future__ import annotations

import concurrent.futures
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import re
import sys
from time import monotonic

from .capture_status import inspect_target
from .draft_chat import HISTORY_QUEUE, Result, SAMPLES, _one_history
from .game import GameState, HEX_QUEUES, report_size_ok
from .live import LiveReader
from .match_report import format_match_report
from .report_clipboard import open_report
from .vision import window as win

STALE = "本局队伍或窗口发生变化，已取消简报"
NO_TEAM = "暂时无法核实本局己方阵容，未发送"
NO_STATS = "本局队友的近期战绩暂缺，未发送"


@dataclass(frozen=True)
class Request:
    state: GameState
    target: tuple
    deadline: float
    limit: int
    automatic: bool = False


def playing(state):
    return bool(state.connected and state.is_hex and state.queue_id in HEX_QUEUES
                and state.in_game and state.phase == "InProgress" and state.game_id)


def ready(state):
    count = len(state.match_seats)
    return bool(playing(state) and report_size_ok(state, count) and state.hero_id
                and len({p.cell for p in state.match_seats}) == count
                and all(p.hero for p in state.match_seats)
                and len({p.hero for p in state.match_seats}) == count
                and any(p.hero == state.hero_id for p in state.match_seats))


def same_game(first, current):
    return (ready(first) and ready(current) and first.custom_game == current.custom_game
            and (first.game_root, first.game_id, first.queue_id, first.hero_id, first.match_seats)
            == (current.game_root, current.game_id, current.queue_id, current.hero_id, current.match_seats))


def _verified_team(state, live):
    if live.get("unresolved_team") or not isinstance(live.get("allies"), list):
        return False
    members = [state.hero_id, *live["allies"]]
    return (not live.get("result") and len(members) == len(state.match_seats)
            and set(members) == {seat.hero for seat in state.match_seats})


def prepare(state, store, limit, client, active):
    """Read only this team's official Mayhem history, and never send on the worker."""
    if not ready(state) or client is None or limit not in SAMPLES or not active():
        return Result(NO_TEAM)
    reader = LiveReader(store)
    if not _verified_team(state, reader.read(state.hero_id)) or not active():
        return Result(NO_TEAM)
    with concurrent.futures.ThreadPoolExecutor(max_workers=5, thread_name_prefix="match-history") as pool:
        jobs = [pool.submit(_one_history, client, seat, HISTORY_QUEUE, limit, active)
                for seat in state.match_seats]
        rows = [job.result() for job in jobs]
    if not active() or not _verified_team(state, reader.read(state.hero_id)) or not active():
        return Result(STALE)
    if not any(rows) and not state.custom_game:
        return Result(NO_STATS)
    return Result("", format_match_report(state.match_seats, rows, store, limit, custom=state.custom_game),
                  valid_count=sum(row is not None for row in rows))


def game_target():
    hwnd = win.find_game_window()
    if not hwnd or win.foreground_window() != hwnd:
        return None
    try:
        check = inspect_target(hwnd)
        if check.allowed and check.target and check.target.process.started:
            return check.target.identity
    except OSError:
        pass
    return None


class _Keyboard(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Payload(ctypes.Union):
    # INPUT's largest member is MOUSEINPUT, 32 bytes on Windows x64.
    _fields_ = [("keyboard", _Keyboard), ("padding", ctypes.c_byte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24))]


class _Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("payload", _Payload)]


def team_command(text, *, custom=False, count=5):
    # Only this single, bounded report format is accepted. Never honor a caller's
    # channel prefix, newlines, tabs, navigation keys or additional commands.
    mode = "海克斯匹配" if custom else "海克斯"
    if (not isinstance(text, str) or len(text) > 120 or len(text.encode("utf-8")) > 235
            or not re.fullmatch(mode + r"近(?:20|50|100)场 胜率/KDA [\u4e00-\u9fffA-Za-z0-9| .%+/]+", text)
            or not 1 <= count <= 5 or (count != 5 and not custom)
            or text.count("|") != count-1 or re.search(r"/(?!KDA |\d)", text)):
        raise ValueError("战绩简报格式不正确")
    return "/team " + text


_ENTER = (0x0D,)
_PASTE = (0x11, 0x56)
# Set 1 scan codes for main Enter, left Ctrl and V. None has an E0 prefix.
_SCAN_CODES = {0x0D: 0x1C, 0x11: 0x1D, 0x56: 0x2F}
_KEYEVENTF_KEYUP = 0x02
_KEYEVENTF_UNICODE = 0x04
_KEYEVENTF_SCANCODE = 0x08
_HOLD_MS = 60


def _events(keys):
    # Keep VKs in the release queue for GetAsyncKeyState. SendInput receives
    # only the physical scan code on both edges, or a separate Unicode packet.
    events = (_Input * len(keys))()
    for i, (vk, code, flags) in enumerate(keys):
        if vk:
            code = _SCAN_CODES[vk]
            flags |= _KEYEVENTF_SCANCODE
        events[i] = _Input(1, _Payload(keyboard=_Keyboard(0, code, flags, 0, 0)))
    return events


def _unicode(command):
    return _events([(0, ord(c), _KEYEVENTF_UNICODE | edge)
                    for c in command for edge in (0, _KEYEVENTF_KEYUP)])


def busy(ignore=()):
    if sys.platform != "win32":
        return True
    # Never press or release a key already held by the player. While a report
    # key is down the controller excludes only that submission's own keys.
    return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000
               for k in (0x0D, 0x1B, 0x09, 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x56)
               if k not in ignore)


class ChatGuard:
    """Observe only chat-open/close keys in the foreground game, never the typed text."""
    def __init__(self):
        self.game = None
        self.enter = self.editing = False

    def poll(self, game, enter, escape):
        if self.game != game:
            self.game, self.enter, self.editing = game, False, False
        if escape:
            self.editing = False
        elif enter and not self.enter:
            self.editing = not self.editing
        self.enter = enter


class _GuiInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
                ("menu", wintypes.HWND), ("move", wintypes.HWND), ("caret", wintypes.HWND),
                ("rect", wintypes.RECT)]


def game_focus(hwnd):
    # A native edit control, IME dialog or menu must not receive the initial Enter.
    info = _GuiInfo()
    info.size = ctypes.sizeof(info)
    return bool(ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info))
                and info.active == hwnd and info.focus == hwnd and not info.caret
                and not info.menu and not info.move)


def _write(events):
    send = ctypes.windll.user32.SendInput
    send.argtypes = [wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int]
    send.restype = wintypes.UINT
    return send(len(events), events, ctypes.sizeof(_Input))


@dataclass(frozen=True)
class Outcome:
    message: str
    attempted: bool
    code: str


class Submission:
    """UI-thread steps. Each delay starts after the previous step has actually run."""
    def __init__(self, request, text, active, owner):
        self.command = team_command(text, custom=request.state.custom_game,
                                    count=len(request.state.match_seats))
        self.request, self.active, self.owner = request, active, owner
        self.lease = None
        self.restore_after = 0.
        self.stage = "open"
        self.attempted = False
        self.done = None
        self._releases = ()

    @property
    def held_vks(self) -> frozenset[int]:
        return frozenset(vk for vk, _, _ in self._releases if vk)

    def _release(self):
        # Key-up is cleanup even after focus loss, Esc, shutdown or a partial
        # write. Never repeat a key-down, or release an unaccepted key.
        if self._releases:
            try:
                written = _write(_events(self._releases))
            except Exception:
                return False
            self._releases = self._releases[written:]
        return not self._releases

    def _allowed(self, ignore=()):
        target = self.request.target
        return (self.active() and game_target() == target and not busy(ignore) and game_focus(target[0])
                and self.active() and win.foreground_window() == target[0])

    def _end(self, message, code):
        self._release()
        self.done = Outcome(message, self.attempted, code)
        return self.done

    def _incomplete(self):
        return self._end("系统未完整接收按键，请检查聊天框。不会自动重发", self.stage + "_incomplete")

    def advance(self):
        """Return milliseconds to wait or the terminal result. The owner always calls restore()."""
        if self.done:
            return self.done
        try:
            return self._step()
        except Exception:
            self._end("无法确认键盘输入，请查看队聊。不会自动重发", "input_error")
            raise

    def _step(self):
        if self._releases:
            held = self.held_vks
            if not self._release():
                return self._incomplete()
            # GetAsyncKeyState may still reflect the release just queued. The
            # following press always rechecks all keys without an exclusion.
            if self.stage != "send" and not self._allowed(held):
                return self.cancel()
            return self._next_stage()

        if not self._allowed():
            return self.cancel()
        stage = self.stage
        if stage == "body":
            self.lease = open_report(self.owner, self.command)
            keys = _PASTE if self.lease else ()
            if not self._allowed():
                return self.cancel()
        else:
            keys = _ENTER
        events = _events([(vk, 0, 0) for vk in keys]) if keys else _unicode(self.command)
        if self.lease and not self.lease.current():
            return self._end("剪贴板已变化或正在使用，已停止。请检查聊天框", "clipboard_changed")
        if (not self.active() or win.foreground_window() != self.request.target[0] or busy()
                or not game_focus(self.request.target[0])):
            return self.cancel()
        # A partial write may already have changed the game. Never retry it.
        try:
            written = _write(events)
            self.attempted |= written > 0
            if keys:
                self._releases = tuple((vk, 0, _KEYEVENTF_KEYUP) for vk in reversed(keys[:written]))
            elif written % 2:
                # An odd count ended with an unmatched Unicode packet.
                self._releases = ((0, ord(self.command[written // 2]), _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP),)
        finally:
            if stage == "body" and self.lease:
                # SendInput queues the paste. An immediate cancellation or partial
                # write must not expose the previous clipboard to a queued Ctrl+V.
                self.restore_after = monotonic() + .50
        if written != len(events):
            return self._incomplete()
        return _HOLD_MS if keys else self._next_stage()

    def _next_stage(self):
        if self.stage == "open":
            self.stage = "body"
            return 230
        if self.stage == "body":
            self.stage = "send"
            return 260
        path = "paste" if self.lease else "keyboard"
        return self._end("已尝试粘贴并回车，请在己方队聊确认" if self.lease else
                         "已尝试键盘输入，请在己方队聊确认", path + "_attempted")

    def cancel(self):
        if self.done:
            return self.done
        return self._end("已停止输入，请检查并关闭聊天框" if self.attempted else STALE, self.stage + "_cancelled")

    def restore(self):
        if not self.done:
            self.cancel()
        released = self._release()
        if self.lease is not None:
            if monotonic() < self.restore_after or not self.lease.restore():
                return False
            self.lease = None
        return released


def submit(request, text, active, owner):
    return Submission(request, text, active, owner)
