"""One in-game report. Check the game before each input and never resend."""
from __future__ import annotations

import concurrent.futures
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import struct
import sys
from time import monotonic, sleep

from .capture_status import inspect_target
from .draft_chat import HISTORY_QUEUE, Result, SAMPLES, _one_history
from .game import GameState, HEX_QUEUES, report_size_ok
from .live import LiveReader
from .match_report import format_match_report
from .report_clipboard import open_report
from .report_lines import opponent_lines, valid_match_lines, valid_opponent_lines
from .vision import window as win

STALE = "本局队伍或窗口发生变化，已取消简报"
NO_TEAM = "暂时无法核实本局己方阵容，未发送"
NO_STATS = "本局队友的近期战绩暂缺，未发送"
NO_OPPONENTS = "暂时无法核实对方阵容，未发送"
NO_OPPONENT_STATS = "对方战绩不全，未发送排名"
INPUT_TIMEOUT = 9.0


@dataclass(frozen=True)
class Request:
    state: GameState
    target: tuple
    deadline: float
    limit: int
    automatic: bool = False
    coach: bool = False
    opponent: bool = False

    def matches(self, current):
        return same_game(self.state, current) and (
            not self.opponent or self.state.opponent_seats == current.opponent_seats)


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


def opponents_ready(state):
    seats = state.opponent_seats
    if not (ready(state) and isinstance(state.game_id, str) and state.game_id.isascii()
            and state.game_id.isdecimal() and report_size_ok(state, len(seats))
            and len({s.cell for s in seats}) == len(seats)
            and len({s.hero for s in seats}) == len(seats)
            and all(s.hero and (s.puuid or s.summoner_id) for s in seats)):
        return False
    for key in ("puuid", "summoner_id"):
        values = [getattr(s, key) for s in (*state.match_seats, *seats) if getattr(s, key)]
        if len(values) != len(set(values)):
            return False
    return True


def prepare_opponents(state, store, limit, client, active):
    """Check both sides before and after reading the other team's visible records."""
    if not opponents_ready(state) or client is None or limit not in SAMPLES or not active():
        return Result(NO_OPPONENTS)
    heroes = [s.hero for s in state.opponent_seats]
    reader = LiveReader(store)

    def verified():
        current = reader.read(state.hero_id)
        other = current.get("enemies")
        return (_verified_team(state, current) and not current.get("unresolved_opponents")
                and isinstance(other, list) and len(other) == len(heroes) and set(other) == set(heroes))

    if not verified() or not active():
        return Result(NO_OPPONENTS)
    with concurrent.futures.ThreadPoolExecutor(max_workers=5, thread_name_prefix="match-history") as pool:
        jobs = [pool.submit(_one_history, client, seat, HISTORY_QUEUE, limit, active,
                            opponent=True, return_status=True)
                for seat in state.opponent_seats]
        checked = []
        for job in jobs:
            value = job.result()
            # Keep compatibility with the small test/fallback clients that
            # return Stats directly instead of the status pair.
            if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], str):
                checked.append(value)
            else:
                checked.append((value, "ok" if value else "empty"))
        rows = [value for value, _ in checked]
        # The match-history service can expose an empty first page while the
        # current room is still being indexed. Retry only that benign empty
        # response once. Permission, privacy and transport failures remain a
        # hard failure and are never turned into guessed rankings.
        retry = [index for index, (value, status) in enumerate(checked)
                 if value is None and status == "empty"]
        if retry and active():
            sleep(.2)
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(retry),
                                                       thread_name_prefix="match-history-retry") as pool:
                jobs = {index: pool.submit(_one_history, client, state.opponent_seats[index],
                                           HISTORY_QUEUE, limit, active, opponent=True)
                        for index in retry}
                for index, job in jobs.items():
                    rows[index] = job.result()
    if not active() or not verified() or not active():
        return Result(STALE)
    if not all(rows):
        return Result(NO_OPPONENT_STATS, valid_count=sum(row is not None for row in rows))
    return Result("", opponent_lines(heroes, rows, limit), valid_count=len(rows))


def prepare_coach(state, store, active):
    """Use the current game roster, without reading anyone's match history."""
    from .coach import format_coach

    if not ready(state) or not active():
        return Result(NO_TEAM)
    live = LiveReader(store).read(state.hero_id)
    if not _verified_team(state, live) or not active():
        return Result(NO_TEAM)
    try:
        text = format_coach([s.hero for s in state.match_seats], store, enemies=live.get("enemies", ()))
    except ValueError:
        return Result(NO_TEAM)
    return Result("", text) if active() else Result(STALE)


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


def team_commands(text, *, custom=False, count=5, coach=False) -> tuple[str, ...]:
    """Validate the requested report before opening chat. LF is a separator only."""
    if type(coach) is not bool or type(custom) is not bool or type(count) is not int:
        raise ValueError("队伍简报格式不正确")
    if coach:
        from .coach import valid_coach_lines

        if not valid_coach_lines(text):
            raise ValueError("教练简报格式不正确")
    elif not 1 <= count <= 5 or (count != 5 and not custom) or not valid_match_lines(text, count):
        raise ValueError("战绩简报格式不正确")
    lines = text.split("\n")
    if len(lines) != (1 if coach else count) or any(
            not line or not line.isprintable() or line.startswith("/")
            or len(line.encode("utf-16-le")) > 240 or len(line.encode("utf-8")) > 235
            for line in lines):
        raise ValueError("队伍简报格式不正确")
    return tuple("/team " + line for line in lines)


_ENTER = (0x0D,)
_PASTE = (0x11, 0x56)
# Set 1 scan codes for main Enter, left Ctrl and V. None has an E0 prefix.
_SCAN_CODES = {0x0D: 0x1C, 0x11: 0x1D, 0x56: 0x2F}
_KEYEVENTF_KEYUP = 0x02
_KEYEVENTF_UNICODE = 0x04
_KEYEVENTF_SCANCODE = 0x08
_HOLD_MS = 60
_LINE_GAP_MS = 600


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
    # KEYBDINPUT.wScan is a WORD. Non-BMP titles need both UTF-16 surrogates.
    units = struct.iter_unpack("<H", command.encode("utf-16-le"))
    return _events([(0, unit, _KEYEVENTF_UNICODE | edge)
                    for (unit,) in units for edge in (0, _KEYEVENTF_KEYUP)])


def _clipboard_sequence():
    # Observe copies without opening or reading the user's clipboard. The lease
    # verifies its own updates once a paste is possible.
    return ctypes.windll.user32.GetClipboardSequenceNumber()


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
        if type(request.opponent) is not bool or (request.coach and request.automatic):
            raise ValueError("简报发送方式异常")
        if request.opponent:
            if (request.automatic is not False or request.coach is not False
                    or not opponents_ready(request.state) or not valid_opponent_lines(
                        text, [s.hero for s in request.state.opponent_seats])):
                raise ValueError("对方排名仅限局内手动发送")
            self.commands = tuple("/all " + line for line in text.split("\n"))
        else:
            self.commands = team_commands(text, custom=request.state.custom_game,
                                          count=len(request.state.match_seats), coach=request.coach)
        self.index = 0
        self.request, self.active, self.owner = request, active, owner
        self.lease = None
        self._sequence = None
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
                and self.active() and monotonic() < self.request.deadline
                and win.foreground_window() == target[0])

    def _end(self, message, code):
        self._release()
        self.done = Outcome(message, self.attempted, code)
        return self.done

    def _incomplete(self):
        return self._end("系统未完整接收按键，请检查聊天框。不会自动重发", self.stage + "_incomplete")

    def _clipboard_changed(self):
        return self._end("剪贴板已变化或正在使用，已停止。请检查聊天框", "clipboard_changed")

    def advance(self):
        """Return milliseconds to wait or the terminal result. The owner always calls restore()."""
        if self.done:
            return self.done
        try:
            return self._step()
        except Exception:
            self._end("无法确认键盘输入，请查看聊天框。不会自动重发", "input_error")
            raise

    def _step(self):
        if self._releases:
            held = self.held_vks
            if not self._release():
                return self._incomplete()
            # GetAsyncKeyState may still reflect the release just queued. The
            # following press always rechecks all keys without an exclusion.
            last = self.stage == "send" and self.index + 1 == len(self.commands)
            if not last and not self._allowed(held):
                return self.cancel()
            return self._next_stage()

        if not self._allowed():
            return self.cancel()
        if self.lease is None:
            sequence = _clipboard_sequence()
            if self._sequence is not None and sequence != self._sequence:
                return self._clipboard_changed()
            self._sequence = sequence
        stage = self.stage
        command = self.commands[self.index]
        if stage == "body":
            if self.index == 0:
                self.lease = open_report(self.owner, command)
            elif self.lease and not self.lease.replace(command):
                return self._clipboard_changed()
            keys = _PASTE if self.lease else ()
            if not self._allowed():
                return self.cancel()
        else:
            keys = _ENTER
        events = _events([(vk, 0, 0) for vk in keys]) if keys else _unicode(command)
        if ((self.lease is not None and not self.lease.current())
                or (self.lease is None and self._sequence != _clipboard_sequence())):
            return self._clipboard_changed()
        if (not self.active() or monotonic() >= self.request.deadline
                or win.foreground_window() != self.request.target[0] or busy()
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
                unit = events[written - 1].payload.keyboard.scan
                self._releases = ((0, unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP),)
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
        self.index += 1
        if self.index < len(self.commands):
            self.stage = "open"
            return _LINE_GAP_MS
        path = "paste" if self.lease else "keyboard"
        if self.request.opponent:
            return self._end(f"已尝试输入 {self.index} 行对方排名，请在所有人频道确认", path + "_attempted")
        content = "1 条阵容建议" if self.request.coach else f"{self.index} 行简报"
        return self._end(f"已尝试输入 {content}，请在己方队聊确认", path + "_attempted")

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
