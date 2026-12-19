"""Loopback-only League Client access. Normal polling remains read-only.

LCU credentials exist only in a short-lived connection object in memory.  No
request URL, response body or underlying exception is put in user-facing errors.
"""
from __future__ import annotations

import os
import re
import time
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import psutil
import requests
from urllib3.exceptions import InsecureRequestWarning

from .live import live_champion
from .report_lines import DRAFT_CHAT_LIMIT, valid_lines

HEX_QUEUES = frozenset({2400, 2410, 3270})
_CURRENT_SUMMONER = "/lol-summoner/v1/current-summoner"
LCU_ROUTES = frozenset({
    "/lol-gameflow/v1/session",
    "/lol-gameflow/v1/gameflow-phase",
    "/lol-champ-select/v1/session",
    _CURRENT_SUMMONER,
    "/lol-matchmaking/v1/ready-check",
})
LCU_WRITE_ROUTES = frozenset({"/lol-matchmaking/v1/ready-check/accept"})
IN_GAME_PHASES = frozenset({"GameStart", "InProgress", "Reconnect"})
_CLIENT_NAMES = {"leagueclient.exe", "leagueclientux.exe", "leagueclientuxrender.exe"}
_AUTH_CLIENT_NAMES = frozenset({"leagueclient.exe", "leagueclientux.exe"})
_ACCOUNT = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ROOM = re.compile(r"[A-Za-z0-9_~+-][A-Za-z0-9_@.+:~-]{0,255}")
_MESSAGE_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.:~-]{0,127}")
_CHATS = "/lol-chat/v1/conversations"


def _valid_account(value):
    return (isinstance(value, str) and bool(_ACCOUNT.fullmatch(value)) and bool(value.strip("0-"))
            and value.lower() not in {"null", "undefined", "current-summoner"})


@dataclass(frozen=True, repr=False)
class DraftSeat:
    cell: int
    hero: str
    puuid: str = ""
    summoner_id: str = ""


def _draft_seats(selection, state=None) -> tuple[DraftSeat, ...]:
    """Preserve the client's displayed order, including unpicked and private slots."""
    players = selection.get("myTeam")
    if state is None:
        state = GameState(queue_id=_queue_id(selection.get("queueId")),
                          custom_game=selection.get("isCustomGame") is True)
    if (not isinstance(players, list) or not report_size_ok(state, len(players))
            or not _queue_compatible(selection.get("queueId"), state.queue_id)
            or (state.queue_id == 3270 and state.custom_game != (selection.get("isCustomGame") is True))):
        return ()
    result = []
    for row in players:
        if not isinstance(row, dict):
            return ()
        cell = str(row.get("cellId"))
        if not re.fullmatch(r"[0-9]{1,2}", cell):
            return ()
        own = cell == str(selection.get("localPlayerCellId"))
        visible = own or (row.get("nameVisibilityType") in (None, "", "VISIBLE", "PUBLIC", "SHOWN")
                          and not row.get("isAnonymous"))
        account = row.get("puuid") if visible else None
        if not _valid_account(account):
            account = ""
        sid = str(row.get("summonerId", "")) if visible else ""
        result.append(DraftSeat(int(cell), _positive_id(row.get("championId")) or "", account,
                                sid if re.fullmatch(r"[1-9][0-9]{0,19}", sid) else ""))
    if len({s.cell for s in result}) != len(result) or not any(
            str(s.cell) == str(selection.get("localPlayerCellId")) for s in result):
        return ()
    for attr in ("puuid", "summoner_id"):
        values = [getattr(s, attr) for s in result if getattr(s, attr)]
        if len(values) != len(set(values)):
            return ()
    return tuple(result)


def _room_id(value):
    """Normalize only a JID separator, never general URL escapes or a path."""
    if not isinstance(value, str):
        return ""
    value = value.strip(" \t").replace("%40", "@")
    if not _ROOM.fullmatch(value) or value.lower() in {"0", "null", "undefined"}:
        return ""
    local, at, domain = value.partition("@")
    if at and (not domain or "@" in domain):
        return ""
    return local + at + domain.lower()


def _draft_room(selection):
    chat = selection.get("chatDetails")
    if not isinstance(chat, dict):
        return ""
    # Some clients leave the primary field blank while supplying the room name.
    return _room_id(chat.get("multiUserChatId")) or _room_id(chat.get("chatRoomName"))


def _conversation_matches(expected, row):
    # An opaque conversation ID may be accompanied by the actual room JID.
    # Never let a bare ID override a conflicting fully-qualified room.
    values = {_room_id(row.get(key)) for key in ("id", "jid", "pid")} - {""}
    full = {value for value in values if "@" in value}
    if full:
        if len(full) != 1:
            return False
        jid = next(iter(full))
        return expected == jid or expected == jid.partition("@")[0]
    return expected.partition("@")[0] in values


def _own_chat_message(message, owner, room):
    """Only use a message attributed to the local seat, never text alone."""
    if (not isinstance(message, dict) or message.get("type") != "chat"
            or message.get("isHistorical", False) is not False
            or any(key in message and _room_id(message[key]) != room
                   for key in ("conversationId", "roomId"))):
        return False
    puuid = message.get("fromPuuid")
    sid = str(message.get("fromSummonerId") or "")
    if sid == "0":
        sid = ""
    if ((puuid and not _valid_account(puuid)) or (sid and not re.fullmatch(r"[1-9][0-9]{0,19}", sid))
            or (puuid and owner.puuid and puuid != owner.puuid)
            or (sid and owner.summoner_id and sid != owner.summoner_id)):
        return False
    return bool((puuid and puuid == owner.puuid) or (sid and sid == owner.summoner_id))


def _same_report_body(received, body):
    """The client may return CRLF. A merged, truncated or edited report is unverified."""
    return isinstance(received, str) and received.replace("\r\n", "\n") == body


def _match_id(data):
    value = str(data.get("gameId") or "")
    return value if re.fullmatch(r"[1-9][0-9]{0,19}", value) else ""


@dataclass(frozen=True)
class DraftSlots:
    """Only champion IDs, in client order. An empty slot still occupies space."""
    team: tuple[str | None, ...] = ()
    bench: tuple[str | None, ...] = ()

    @classmethod
    def from_selection(cls, selection):
        def slots(rows):
            return tuple(_positive_id(row.get("championId")) if isinstance(row, dict) else None
                         for row in rows) if isinstance(rows, list) else ()

        team = slots(selection.get("myTeam"))
        bench = slots(selection.get("benchChampions")) if selection.get("benchEnabled") is not False else ()
        return cls(team if len(team) <= 5 else (), bench[:10])


@dataclass
class GameState:
    connected: bool = False
    phase: str = "Disconnected"
    hero_id: str | None = None
    team_ids: list[str] = field(default_factory=list)
    game_id: str = ""
    queue_id: int | None = None
    is_hex: bool = False
    in_game: bool = False
    game_root: Path | None = None
    error: str = ""
    bench_ids: list[str] = field(default_factory=list)
    # Never include player identifiers or chat metadata in diagnostics or saved history.
    draft_seats: tuple[DraftSeat, ...] = field(default=(), repr=False)
    draft_room: str = field(default="", repr=False)
    draft_slots: DraftSlots | None = None
    match_seats: tuple[DraftSeat, ...] = field(default=(), repr=False)
    custom_game: bool = False
    draft_issue: str = ""
    draft_flow_id: str = field(default="", repr=False)
    opponent_seats: tuple[DraftSeat, ...] = field(default=(), repr=False)


def report_size_ok(state: GameState, count: int) -> bool:
    """Only an explicitly confirmed custom Mayhem game may have fewer than five allies."""
    return type(count) is int and (count == 5 or (
        state.queue_id == 3270 and state.custom_game is True and 1 <= count < 5))


def _match_visible(row):
    return (not row.get("isAnonymous") and
            row.get("nameVisibilityType") in (None, "", "VISIBLE", "PUBLIC", "SHOWN"))


def _match_seat(row, position=0):
    visible = _match_visible(row)
    account = row.get("puuid") if visible else None
    sid = str(row.get("summonerId", "")) if visible else ""
    return DraftSeat(position, _positive_id(row.get("championId")) or "",
                     account if _valid_account(account) else "",
                     sid if re.fullmatch(r"[1-9][0-9]{0,19}", sid) else "")


def _same_player(a, b):
    return bool((a.puuid and a.puuid == b.puuid) or
                (a.summoner_id and a.summoner_id == b.summoner_id))


def _conflict(a, b):
    return any(left and right and left != right for left, right in (
        (a.puuid, b.puuid), (a.summoner_id, b.summoner_id), (a.hero, b.hero)))


def _match_roster(data, state, previous):
    """Bind an explicitly identified local player to one team, never by name or row number."""
    if (previous.game_id == state.game_id and previous.queue_id is not None
            and previous.queue_id != state.queue_id):
        return ()
    prior = previous.match_seats if (
        previous.connected and previous.is_hex and previous.custom_game == state.custom_game and
        (previous.game_root, previous.game_id, previous.queue_id) ==
        (state.game_root, state.game_id, state.queue_id)) else ()
    prior_self = next((s for s in prior if s.hero == previous.hero_id), None)
    local = data.get("localPlayer") or {}
    rows = data.get("playerChampionSelections") or []
    if (not isinstance(local, dict) or not _match_visible(local)
            or not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows)):
        return ()
    me = _match_seat(local)
    if prior_self:
        if _conflict(me, prior_self):
            return ()
        if not (me.puuid or me.summoner_id):
            me = prior_self
    if not (me.puuid or me.summoner_id):
        return ()
    teams = []
    for key in ("teamOne", "teamTwo"):
        team = data.get(key)
        if team is None or team == []:
            continue
        if not isinstance(team, list) or not all(isinstance(r, dict) for r in team):
            return ()
        teams.append(tuple(_match_seat(r, i) for i, r in enumerate(team)))
    # An incomplete or contradictory current roster cannot be repaired from an earlier poll.
    selections = [_match_seat(row) for row in rows]
    if not teams and all(_match_visible(r) for r in rows):
        if (state.custom_game and any(s.puuid or s.summoner_id for s in selections)
                and not any(_same_player(s, me) for s in selections)):
            return ()
        if prior:
            teams = [prior]
        elif state.custom_game:
            # On a mid-match restart we can prove only our own identity here.
            # LiveReader still has to confirm that there are no other allies.
            teams = [(me,)]
    players = [seat for team in teams for seat in team]
    for attr in ("puuid", "summoner_id"):
        values = [getattr(s, attr) for s in players if getattr(s, attr)]
        if len(values) != len(set(values)):
            return ()
    found = [(team, s) for team in teams for s in team if _same_player(s, me)]
    if len(found) != 1:
        return ()
    team, mine = found[0]
    if (not report_size_ok(state, len(team)) or _conflict(mine, me)
            or (prior and len(team) != len(prior))):
        return ()
    result = []
    local_hero = None
    for seat in team:
        matched = [s for s in selections if _same_player(s, seat)]
        if len(matched) > 1 or (matched and _conflict(seat, matched[0])):
            return ()
        hero = seat.hero or (matched[0].hero if matched else "")
        if not hero and state.custom_game:
            if seat.cell == mine.cell:
                hero = me.hero
            if not hero:
                known = [s for s in prior if _same_player(s, seat) and not _conflict(s, seat)]
                if len(known) == 1:
                    hero = known[0].hero
        if not hero:
            return ()
        seat = replace(seat, hero=hero)
        if seat.cell == mine.cell:
            if _conflict(seat, me) or (state.hero_id and state.hero_id != hero):
                return ()
            local_hero = hero
        if prior:
            old = next((s for s in prior if s.hero == hero), None)
            if not old or _conflict(old, seat) or any(
                    _same_player(s, seat) and s.hero != hero for s in prior):
                return ()
        result.append(seat)
    if not local_hero or len({s.hero for s in result}) != len(team):
        return ()
    state.hero_id = local_hero
    state.team_ids = [s.hero for s in result]
    return tuple(result)


def _opponent_roster(data, state):
    """Use only the other side of this live, locally identified gameflow roster."""
    if not state.match_seats or state.phase != "InProgress" or data.get("isSpectating"):
        return ()
    mine = next((s for s in state.match_seats if s.hero == state.hero_id), None)
    teams = [data.get(key) for key in ("teamOne", "teamTwo")]
    if not mine or not all(isinstance(t, list) and all(isinstance(r, dict) for r in t)
                           and report_size_ok(state, len(t)) for t in teams):
        return ()
    other = [t for t in teams if not any(_same_player(_match_seat(r), mine) for r in t)]
    if len(other) != 1 or not report_size_ok(state, len(other[0])):
        return ()
    selections = data.get("playerChampionSelections") or []
    if not isinstance(selections, list) or not all(isinstance(r, dict) for r in selections):
        return ()
    choices = [_match_seat(r) for r in selections]
    seats = []
    for i, row in enumerate(other[0]):
        seat = _match_seat(row, i)
        if not (seat.puuid or seat.summoner_id) or row.get("isBot") or row.get("bot"):
            return ()
        matched = [p for p in choices if _same_player(p, seat)]
        if len(matched) > 1 or (matched and _conflict(seat, matched[0])):
            return ()
        if not seat.hero and matched:
            seat = replace(seat, hero=matched[0].hero)
        if not seat.hero or any(s.hero == seat.hero or _same_player(s, seat) for s in seats):
            return ()
        seats.append(seat)
    return tuple(seats)


def _visible_roster_rows(data):
    """Return the two live team lists when the client supplied them.

    An absent list is common for a short GameStart/Reconnect transition.  A
    present list with hidden or contradictory rows is different and must not
    be treated as a transient omission, because reusing that snapshot could
    publish a player who is no longer verified in the current game.
    """
    teams = (data.get("teamOne"), data.get("teamTwo")) if isinstance(data, dict) else (None, None)
    missing = [team is None or team == [] for team in teams]
    if all(missing):
        return None
    if any(missing):
        return ()
    if not all(isinstance(team, list) and all(isinstance(row, dict) for row in team)
               for team in teams):
        return ()
    rows = [row for team in teams for row in team]
    if any(not _match_visible(row) for row in rows):
        return ()
    return tuple(rows)


def _same_roster_snapshot(previous: GameState, data) -> bool:
    """Whether explicit live rows still identify the previously confirmed game."""
    rows = _visible_roster_rows(data)
    if rows is None:
        return True
    if not rows or not (previous.match_seats or previous.opponent_seats):
        return False
    old = (*previous.match_seats, *previous.opponent_seats)
    if len(rows) != len(old):
        return False
    current = [_match_seat(row, i) for i, row in enumerate(rows)]
    if any(not (seat.puuid or seat.summoner_id) for seat in current):
        return False
    for seat in current:
        matches = [prior for prior in old if _same_player(prior, seat)]
        if len(matches) != 1 or _conflict(matches[0], seat):
            return False
    return True


def _can_retain_live_roster(previous: GameState, state: GameState, data) -> bool:
    """Keep a confirmed roster only for an unchanged, temporarily incomplete game."""
    if not (previous.in_game and state.in_game
            and previous.phase in IN_GAME_PHASES and state.phase in IN_GAME_PHASES
            and previous.game_root == state.game_root
            and previous.game_id and previous.game_id == state.game_id
            and previous.queue_id == state.queue_id
            and previous.custom_game == state.custom_game
            and (previous.match_seats or previous.opponent_seats)):
        return False
    # A visible privacy change is an explicit revocation, not a missing field.
    # Never carry an old identity through it, even if the team arrays happen
    # to remain unchanged for this poll.
    for key in ("localPlayer", "playerChampionSelections"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, dict) and not _match_visible(value):
            return False
        if isinstance(value, list) and any(isinstance(row, dict) and not _match_visible(row)
                                           for row in value):
            return False
    # Explicit privacy or malformed rows invalidate the old proof.  Empty or
    # missing team fields are the client transition we are allowed to bridge.
    rows = _visible_roster_rows(data)
    return rows is None or _same_roster_snapshot(previous, data)


def _live_hero(heroes: dict) -> str | None:
    """Resolve the current player's champion without storing any player data."""
    with requests.Session() as session, warnings.catch_warnings():
        session.trust_env = False
        warnings.simplefilter("ignore", InsecureRequestWarning)
        try:
            data = []
            for route in ("activeplayername", "playerlist"):
                with session.get("https://127.0.0.1:2999/liveclientdata/" + route,
                                 verify=False, allow_redirects=False, timeout=(.25, .5)) as response:
                    if response.status_code != 200 or len(response.content) > 1024 * 1024:
                        return None
                    data.append(response.json())
        except (requests.RequestException, ValueError, OSError):
            return None
    active, players = data
    if not isinstance(active, str) or not active.strip() or not isinstance(players, list):
        return None
    matches = [p for p in players if isinstance(p, dict)
               and active in (p.get("riotId"), p.get("summonerName"))]
    if len(matches) != 1:
        return None
    return live_champion(matches[0], heroes, require_raw=True)


class LiveHeroResolver:
    """Fill a missing gameflow hero on mid-game startup, scoped to one game HWND."""
    def __init__(self):
        self.key = None
        self.hero = None

    def resolve(self, state: GameState, hwnd: int, heroes: dict) -> GameState:
        key = (state.game_id, hwnd) if (state.in_game and state.is_hex and hwnd
                                        and state.phase == "InProgress") else None
        if self.key != key:
            self.key, self.hero = key, None
        if not key:
            return state
        if state.hero_id:
            self.hero = state.hero_id
            return state
        if not self.hero and state.connected:
            self.hero = _live_hero(heroes)
        return replace(state, hero_id=self.hero) if self.hero else state


@dataclass(repr=False)
class _Connection:
    port: int
    password: str = field(repr=False)
    lockfile: Path | None = field(repr=False)
    root: Path


class _LCUError(Exception):
    pass


class _TransientLCUError(_LCUError):
    """A temporary read failure, distinct from denied access or invalid data."""


class DraftChanged(_LCUError):
    """A read before the actual write invalidated the original request."""


class DraftUncertain(_LCUError):
    """A write may already have been accepted. Never follow it with a second message."""


def _game_root(path: Path) -> Path | None:
    """Accept an install root, Game directory, client directory or executable."""
    try:
        path = Path(path).expanduser()
        if path.suffix.lower() == ".exe":
            path = path.parent
        candidates = [path, path / "Game"]
        if path.name.lower() == "leagueclient":
            candidates.insert(0, path.parent / "Game")
        for candidate in candidates:
            if candidate.is_dir() and (candidate / "League of Legends.exe").is_file():
                return candidate.resolve()
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _window_processes() -> list[tuple[int, str]]:
    """Get game/client owners through known window classes, without injection."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    try:
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user.FindWindowW.restype = wintypes.HWND
        user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        found = []
        for class_name, process_name in (("RCLIENT", "leagueclientux.exe"),
                                         ("RiotWindowClass", "league of legends.exe")):
            hwnd = user.FindWindowW(class_name, None)
            pid = wintypes.DWORD()
            if hwnd and user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
                found.append((int(pid.value), process_name))
        return found
    except (OSError, AttributeError):
        return []


def _windows_processes(names: set[str] | frozenset[str]) -> list[tuple[int, str]] | None:
    """Read-only native enumeration; some psutil builds omit live process IDs.

    Returns None only when native enumeration is unavailable. An empty list is
    a completed snapshot with no matching process. Never reads command lines.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
        ]
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        kernel.Process32FirstW.restype = wintypes.BOOL
        kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        kernel.Process32NextW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateToolhelp32Snapshot(0x00000002, 0)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = Entry()
            entry.dwSize = ctypes.sizeof(entry)
            if not kernel.Process32FirstW(handle, ctypes.byref(entry)):
                return None
            matches, all_pids = [], set()
            while True:
                all_pids.add(int(entry.th32ProcessID))
                name = entry.szExeFile.lower()
                if name in names:
                    matches.append((int(entry.th32ProcessID), name))
                if not kernel.Process32NextW(handle, ctypes.byref(entry)):
                    # ERROR_NO_MORE_FILES is the expected end of a snapshot.
                    complete = ctypes.get_last_error() == 18
                    if any(pid not in all_pids for pid, _ in _window_processes()):
                        complete = False
                    return matches if complete else None
        finally:
            kernel.CloseHandle(handle)
    except (OSError, AttributeError):
        return None


def _candidate_processes(names: set[str] | frozenset[str]):
    """Yield only named processes with OS-provided executable paths."""
    native = _windows_processes(names)
    windows = [(pid, name) for pid, name in _window_processes() if name in names]
    seen = set()
    for pid, snapshot_name in windows + (native or []):
        if pid in seen:
            continue
        seen.add(pid)
        try:
            process = psutil.Process(pid)
            name, exe = process.name().lower(), process.exe()
            if name == snapshot_name and name in names and exe:
                yield process, name, Path(exe)
        except (psutil.Error, OSError, ValueError):
            continue
    if native is not None:
        return
    try:
        for process in psutil.process_iter(["name", "exe"]):
            try:
                name = str(process.info.get("name") or "").lower()
                exe = process.info.get("exe")
                if exe and name in names:
                    yield process, name, Path(exe)
            except (psutil.Error, OSError):
                continue
    except psutil.Error:
        pass


def _process_paths() -> list[Path]:
    return [exe.parent for _, _, exe in _candidate_processes(_CLIENT_NAMES | {"league of legends.exe"})]


def _game_process_running() -> bool | None:
    """False is positive evidence from a complete process scan; None is unknown."""
    if any(name == "league of legends.exe" for _, name in _window_processes()):
        return True
    native = _windows_processes({"league of legends.exe"})
    if native is not None:
        return bool(native)
    if os.name == "nt":
        return None  # incomplete native snapshot is not evidence of game exit
    unknown = False
    try:
        for process in psutil.process_iter(["name"]):
            try:
                name = process.info.get("name")
                if isinstance(name, str) and name.lower() == "league of legends.exe":
                    return True
                if name is None:
                    unknown = True
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                unknown = True
    except psutil.Error:
        return None
    return None if unknown else False


def _registry_paths() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg
    paths = []
    keys = (
        r"SOFTWARE\WOW6432Node\Tencent\LOL",
        r"SOFTWARE\Tencent\LOL",
        r"SOFTWARE\Riot Games\League of Legends",
        r"SOFTWARE\WOW6432Node\Riot Games\League of Legends",
    )
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for key in keys:
            try:
                with winreg.OpenKey(hive, key) as handle:
                    for name in ("InstallPath", "InstallLocation", "Location", "Path"):
                        try:
                            value, _ = winreg.QueryValueEx(handle, name)
                            if isinstance(value, str) and value.strip():
                                paths.append(Path(value.strip().strip('"')))
                        except OSError:
                            pass
            except OSError:
                pass
    return paths


def detect_paths() -> list[Path]:
    """Discover validated installations, without recursively scanning disks."""
    candidates = _process_paths() + _registry_paths()
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(key):
            base = Path(os.environ[key])
            candidates += [base / "Riot Games" / "League of Legends", base / "腾讯游戏" / "英雄联盟"]
    # Tencent installations commonly live one level below a drive's LOL folder.
    if os.name == "nt":
        for letter in "CDEFGH":
            base = Path(f"{letter}:/LOL")
            try:
                if base.is_dir():
                    candidates.extend(p for p in base.iterdir() if p.is_dir())
            except OSError:
                pass
    found = []
    seen = set()
    for candidate in candidates:
        root = _game_root(candidate)
        if root is not None and os.path.normcase(str(root)) not in seen:
            found.append(root)
            seen.add(os.path.normcase(str(root)))
    return found


def _positive_id(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    text = str(value or "")
    return text if re.fullmatch(r"[1-9]\d{0,11}", text) else None


def _queue_id(value: Any) -> int | None:
    parsed = _positive_id(value)
    return int(parsed) if parsed is not None else None


def _queue_compatible(value, queue_id):
    # Zero means "not supplied", including when LCU serializes it as a string.
    if value is None or value in ("", "0") or (type(value) is int and value == 0):
        return True
    return queue_id is not None and _queue_id(value) == queue_id


def _current_draft(selection, data, *, display_only=False):
    """A live matchmade draft can be newer than the gameflow summary.

    Keep the room, roster and ID together. Never repair one draft with seats
    from another. An undated, spectating or custom session cannot override
    gameflow. The sender also verifies the actual active room before writing.
    """
    queue = data.get("queue") or {}
    if not isinstance(queue, dict):
        return False
    mode = _queue_id(selection.get("queueId"))
    if (mode not in (2400, 2410) or not _match_id(selection)
            or selection.get("isSpectating") is not False or selection.get("isCustomGame") is not False
            or data.get("isCustomGame")
            or selection.get("benchEnabled") is not True):
        return False
    for value in (queue.get("id"), data.get("queueId")):
        if not _queue_compatible(value, mode) and _queue_id(value) not in (2400, 2410):
            return False
    timer = selection.get("timer")
    if not isinstance(timer, dict) or timer.get("phase") not in ("BAN_PICK", "FINALIZATION"):
        return False
    epoch, left = timer.get("internalNowInEpochMs"), timer.get("adjustedTimeLeftInPhase")
    if (type(epoch) is not int or type(left) is not int or not 0 < left <= 120000
            or not -2500 <= time.time() * 1000 - epoch < left + 1000):
        return False
    if display_only:
        return True
    seats = _draft_seats(selection)
    if len(seats) != 5 or not all(s.puuid or s.summoner_id for s in seats) or not _draft_room(selection):
        return False
    local = data.get("localPlayer")
    if isinstance(local, dict):
        me = _match_seat(local)
        own = next(s for s in seats if str(s.cell) == str(selection["localPlayerCellId"]))
        if ((me.puuid and me.puuid != own.puuid) or
                (me.summoner_id and me.summoner_id != own.summoner_id)):
            return False
    return True


def _custom_match(session, data, queue_id, previous, root):
    """Carry a verified custom queue through zero placeholders in this same match only."""
    game_id = _match_id(data)
    queue = data.get("queue") or {}
    if (not game_id or not isinstance(queue, dict)
            or not _queue_compatible(queue.get("id"), 3270)
            or not _queue_compatible(data.get("queueId"), 3270)):
        return False
    markers = [obj["isCustomGame"] for obj in (session, data) if "isCustomGame" in obj]
    if any(marker is not True for marker in markers):
        return False
    if queue_id == 3270 and markers:
        return True
    return (previous.connected and previous.custom_game and previous.queue_id == 3270
            and previous.phase in {"ChampSelect", *IN_GAME_PHASES}
            and previous.game_root == root and previous.game_id == game_id)


def _argument_value(arguments: list[str], flag: str) -> str | None:
    """Parse one explicitly requested flag, rejecting conflicting duplicates."""
    values = []
    for index, argument in enumerate(arguments):
        if not isinstance(argument, str):
            return None
        if argument.startswith(flag + "="):
            values.append(argument[len(flag)+1:])
        elif argument == flag and index + 1 < len(arguments):
            values.append(arguments[index+1])
    if not values or any(not isinstance(value, str) for value in values):
        return None
    values = [value[1:-1] if len(value) >= 2 and value.startswith('"') and value.endswith('"') else value
              for value in values]
    return values[0] if len(set(values)) == 1 else None


def _process_connection(root: Path) -> _Connection | None:
    """Tencent/WeGame may leave lockfile empty; read validated LCU process flags.

    Never consumes Riot Client tokens or renderer flags. Arguments and secrets
    stay local to this function/connection, with no logging or persistence.
    """
    for process, name, exe in _candidate_processes(_AUTH_CLIENT_NAMES):
        try:
            if name not in _AUTH_CLIENT_NAMES or exe.name.lower() != name or not exe.is_file() or _game_root(exe) != root:
                continue
            arguments = process.cmdline()
            if not isinstance(arguments, list) or len(arguments) > 512:
                continue
            port = _argument_value(arguments, "--app-port")
            password = _argument_value(arguments, "--remoting-auth-token")
            if not port or not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
                continue
            if not password or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,1024}", password):
                continue
            return _Connection(int(port), password, None, root)
        except (psutil.Error, OSError, ValueError, TypeError):
            continue
    return None


class GameClient:
    def __init__(self, game_root: Path | None = None):
        self._preferred = _game_root(game_root) if game_root is not None else None
        self._connection: _Connection | None = None
        self._session = requests.Session()
        self._session.trust_env = False  # never send LCU credentials to a proxy
        self._last = GameState(game_root=self._preferred)
        self._generation = 0
        self._local_summoner: str | None = None
        self._game_missing_since: float | None = None
        self._profile_scope = None
        self._profile_retry_at = 0.

    def close(self) -> None:
        self._connection = None
        self._profile_scope = None
        self._session.close()

    def _discover(self) -> _Connection | None:
        roots = ([self._preferred] if self._preferred else []) + detect_paths()
        if roots and self._preferred is None:
            self._preferred = roots[0]
        seen = set()
        for root in roots:
            if root in seen:
                continue
            seen.add(root)
            # CN client uses the sibling LeagueClient directory; global clients
            # may place their lockfile directly above Game.
            for lockfile in (root.parent / "LeagueClient" / "lockfile", root.parent / "lockfile"):
                try:
                    if lockfile.stat().st_size > 4096:
                        continue
                    parts = lockfile.read_text(encoding="utf-8").strip().split(":")
                    if len(parts) != 5:
                        continue
                    name, pid, port, password, protocol = parts
                    if name != "LeagueClient" or protocol != "https" or not password:
                        continue
                    if not pid.isdecimal() or not psutil.pid_exists(int(pid)):
                        continue
                    if not port.isdecimal() or not 1 <= int(port) <= 65535:
                        continue
                    return _Connection(int(port), password, lockfile, root)
                except (OSError, ValueError, UnicodeError, psutil.Error):
                    continue
            connection = _process_connection(root)
            if connection is not None:
                return connection
        return None

    def _get(self, route: str) -> Any:
        if route not in LCU_ROUTES:
            raise _LCUError("本地客户端请求未允许")
        return self._read(route)

    def _write(self, route: str, payload=None) -> None:
        """Write only to an explicitly allowlisted local-client action."""
        connection = self._connection
        if connection is None or route not in LCU_WRITE_ROUTES:
            raise _LCUError("本地客户端请求未允许")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", InsecureRequestWarning)
                response = self._session.post(
                    f"https://127.0.0.1:{connection.port}{route}",
                    json=payload if payload is not None else {},
                    auth=("riot", connection.password), verify=False,
                    timeout=(.7, 1.2), allow_redirects=False,
                )
            try:
                if response.status_code not in (200, 201, 202, 204):
                    raise _LCUError("本地客户端拒绝了操作")
            finally:
                response.close()
        except (requests.Timeout, requests.ConnectionError):
            raise _TransientLCUError("本地客户端连接超时或中断") from None
        except (requests.RequestException, OSError):
            raise _LCUError("本地客户端连接失败") from None

    def accept_ready_check(self) -> bool:
        """Accept the current matchmaking prompt once, through LCU only."""
        try:
            ready = self._get("/lol-matchmaking/v1/ready-check")
        except (_LCUError, _TransientLCUError):
            return False
        if not isinstance(ready, dict):
            return False
        phase = str(ready.get("state") or "")
        response = str(ready.get("playerResponse") or "")
        if phase not in {"InProgress", "Found", "WaitingForAccept"}:
            return False
        if response in {"Accepted", "Declined"}:
            return False
        try:
            self._write("/lol-matchmaking/v1/ready-check/accept")
        except (_LCUError, _TransientLCUError):
            return False
        return True

    def _read(self, route: str, *, session=None) -> Any:
        connection = self._connection
        if connection is None or not (route in LCU_ROUTES or route == _CHATS or
                re.fullmatch(r"/lol-summoner/v1/summoners/[1-9][0-9]{0,19}", route) or
                re.fullmatch(r"/lol-match-history/v1/products/lol/[A-Za-z0-9_-]{1,128}/matches"
                             r"\?begIndex=[0-9]{1,2}&endIndex=[0-9]{1,2}", route)):
            raise _LCUError("本地客户端请求未允许")
        # A cold five-player lookup can serialize inside the client. Leave the
        # fast gameflow/room timeout alone and prioritize everyone's first page.
        read_timeout = 1.2
        if route.startswith("/lol-match-history/v1/"):
            read_timeout = 4.5 if "?begIndex=0&" in route else 2.35
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", InsecureRequestWarning)
                response = (session or self._session).get(
                    f"https://127.0.0.1:{connection.port}{route}",
                    auth=("riot", connection.password), verify=False,
                    timeout=(0.7, read_timeout), allow_redirects=False,
                )
            try:
                if response.status_code in (408, 500, 502, 503, 504):
                    raise _TransientLCUError("本地客户端状态暂不可用")
                if response.status_code != 200 or len(response.content) > 4 * 1024 * 1024:
                    raise _LCUError("本地客户端状态暂不可用")
                return response.json()
            finally:
                response.close()
        except (requests.Timeout, requests.ConnectionError):
            raise _TransientLCUError("本地客户端连接超时或中断") from None
        except (requests.RequestException, ValueError, OSError):
            raise _LCUError("本地客户端连接失败") from None

    def draft_history(self, seat: DraftSeat, active):
        """Draft and allied reports can only read our own team."""
        yield from self._report_history(seat, active, opponent=False)

    def opponent_history(self, seat: DraftSeat, active):
        """A separate, live-only path for the manual opponent ranking."""
        yield from self._report_history(seat, active, opponent=True)

    def _report_history(self, seat: DraftSeat, active, *, opponent: bool):
        initial = self._last

        def permitted():
            state = self._last
            if (not state.connected or not state.is_hex or self._connection is None
                    or not state.game_id or state.queue_id not in HEX_QUEUES
                    or (state.game_root, state.game_id, state.queue_id, state.phase, state.custom_game)
                    != (initial.game_root, initial.game_id, initial.queue_id, initial.phase, initial.custom_game)):
                return False
            if state.phase == "ChampSelect":
                return (not opponent and bool(state.draft_room) and state.draft_room == initial.draft_room
                        and state.draft_seats == initial.draft_seats
                        and report_size_ok(state, len(state.draft_seats)) and seat in state.draft_seats)
            if not (state.phase == "InProgress" and state.in_game
                    and state.match_seats == initial.match_seats
                    and report_size_ok(state, len(state.match_seats))):
                return False
            if not opponent:
                return seat in state.match_seats
            return (state.opponent_seats == initial.opponent_seats
                    and len(state.opponent_seats) == 5
                    and seat in state.opponent_seats
                    and not any(_same_player(ally, seat) for ally in state.match_seats))

        if not permitted() or not active() or not (seat.puuid or seat.summoner_id):
            return
        account = seat.puuid
        # Reserve time for rechecking the team, room and foreground. Never
        # discard a valid earlier page just because subsequent pages are slow.
        next_page_until = time.monotonic() + 5.5
        with requests.Session() as history:
            history.trust_env = False
            if not account and seat.summoner_id:
                profile = self._read("/lol-summoner/v1/summoners/" + seat.summoner_id, session=history)
                if (not isinstance(profile, dict) or str(profile.get("summonerId")) != seat.summoner_id
                        or (opponent and not _match_visible(profile))):
                    return
                account = profile.get("puuid")
            if not _valid_account(account):
                return
            def page(route):
                payload = self._read(route, session=history)
                games = payload.get("games") if isinstance(payload, dict) else None
                return games.get("games") if isinstance(games, dict) else games

            # A cold history lookup can time out or briefly return an empty first
            # page. Retry just that player's failed GET once within this request.
            retry_available = opponent
            for start in range(0, 100, 20):
                if not permitted() or not active() or (start and time.monotonic() >= next_page_until):
                    return
                route = (f"/lol-match-history/v1/products/lol/{account}/matches"
                         f"?begIndex={start}&endIndex={start+19}")
                try:
                    rows = page(route)
                    retry = retry_available and start == 0 and rows == []
                except _TransientLCUError:
                    if not retry_available:
                        raise
                    retry = True
                if retry:
                    retry_available = False
                    time.sleep(.25)
                    if not permitted() or not active() or time.monotonic() >= next_page_until:
                        return
                    rows = page(route)
                if not permitted() or not active() or not isinstance(rows, list) or not rows:
                    return
                yield account, rows[:100-start]
                if len(rows) != 20:
                    return

    def draft_conversation(self) -> str | None:
        """Return a single verified champion-select conversation, never a party or direct chat."""
        state = self._last
        if not (state.connected and state.phase == "ChampSelect" and state.is_hex
                and state.game_id and state.queue_id in HEX_QUEUES
                and report_size_ok(state, len(state.draft_seats)) and state.draft_room):
            return None
        rows = self._read(_CHATS)
        if not isinstance(rows, list):
            raise _LCUError("无法确认选人聊天室")
        rooms = [r for r in rows if isinstance(r, dict) and r.get("type") == "championSelect"]
        if not rooms:
            return None
        if state.draft_flow_id and len(rooms) != 1:
            raise _LCUError("有多个选人房间，无法确认当前队聊")
        # A lone conversation could still belong to a previous draft. Require
        # an explicit binding, allowing short names but not conflicting JIDs.
        rooms = [r for r in rooms if _conversation_matches(state.draft_room, r)]
        if len(rooms) != 1:
            raise _LCUError("无法确认选人聊天室")
        room = _room_id(rooms[0].get("id"))
        if not room:
            raise _LCUError("无法确认选人聊天室")
        return room

    def post_draft_report(self, room: str, body: str, active, *, coach=False) -> str:
        """Only a fresh, user-triggered report may write to the current team chat."""
        from .coach import valid_coach_lines

        connection = self._connection
        if (not connection or not isinstance(room, str) or not _ROOM.fullmatch(room)
                or not isinstance(body, str) or len(body) > DRAFT_CHAT_LIMIT
                or type(coach) is not bool
                or not (valid_coach_lines(body, draft=True) if coach else valid_lines(body, len(self._last.draft_seats)))
                or not active() or self.draft_conversation() != room
                or self._get("/lol-gameflow/v1/gameflow-phase") != "ChampSelect" or not active()):
            raise DraftChanged("选人状态已变化")
        selection = self._get("/lol-champ-select/v1/session")
        if (not isinstance(selection, dict) or _draft_seats(selection, self._last) != self._last.draft_seats
                or not _queue_compatible(selection.get("queueId"), self._last.queue_id)
                or (_match_id(selection) and _match_id(selection) != self._last.game_id)
                or _draft_room(selection) != self._last.draft_room
                or not active()):
            raise DraftChanged("队伍刚刚发生变化")
        state = self._last
        if coach:
            # Ignore a stale bench suggestion even if the five seated heroes have not changed.
            slots = selection.get("benchChampions")
            available = {_positive_id(slot.get("championId")) for slot in slots[:30] if isinstance(slot, dict)} \
                if selection.get("benchEnabled") is not False and isinstance(slots, list) else set()
            if set(state.bench_ids) != available - {None, ""} or not active():
                raise DraftChanged("备选英雄已变化")
        if state.draft_flow_id:
            # Recheck both sides of a delayed transition. A new flow ID or
            # expired room must not turn a pending F6 into a cross-game post.
            data = self._get("/lol-gameflow/v1/session").get("gameData") or {}
            if (not isinstance(data, dict) or _match_id(selection) != state.game_id
                    or _match_id(data) not in (state.game_id, state.draft_flow_id)
                    or not _current_draft(selection, data) or not active()):
                raise DraftChanged("本局选人状态已变化")
        owner = next(s for s in state.draft_seats if str(s.cell) == str(selection["localPlayerCellId"]))
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", InsecureRequestWarning)
                response = self._session.post(
                    f"https://127.0.0.1:{connection.port}{_CHATS}/{room}/messages",
                    json={"type": "chat", "body": body}, auth=("riot", connection.password),
                    verify=False, timeout=(.7, 1.6), allow_redirects=False)
            try:
                if response.status_code in (400, 401, 403, 404, 405, 409, 413, 422, 429):
                    raise _LCUError("选人队聊拒绝了消息")
                if response.status_code not in (200, 201, 204):
                    raise DraftUncertain("客户端未确认发送")
            finally:
                response.close()
        except (requests.RequestException, ValueError, OSError):
            raise DraftUncertain("客户端未确认发送") from None
        # The write was accepted. A failed check must never become a send failure
        # or authorize an automatic retry, including during a loading transition.
        try:
            if response.status_code == 204 or len(response.content) > 32768:
                return "unconfirmed"
            return self._draft_receipt(connection, state, owner, room, body, response.json(), active)
        except Exception:
            return "unconfirmed"

    def _draft_receipt(self, connection, state, owner, room, body, receipt, active):
        """Read just this POST's own message once. No history or last-message fallback."""
        if (not state.game_id.isdecimal() or not room or _room_id(room) != room
                or (state.hero_id and owner.hero != state.hero_id)
                or not _own_chat_message(receipt, owner, room)
                or not _same_report_body(receipt.get("body"), body)
                or receipt.get("isDeleted") is True or receipt.get("isRetracted") is True):
            return "unconfirmed"
        mid = receipt.get("id")
        if (not isinstance(mid, str) or not _MESSAGE_ID.fullmatch(mid)
                or mid.lower() in {"0", "null", "undefined"} or not active()):
            return "unconfirmed"

        def current():
            if (not active() or self._connection is not connection or self._last is not state
                    or self._get("/lol-gameflow/v1/gameflow-phase") != "ChampSelect"):
                return False
            selection = self._get("/lol-champ-select/v1/session")
            if (_draft_room(selection) != state.draft_room
                    or str(selection.get("localPlayerCellId")) != str(owner.cell)
                    or _draft_seats(selection, state) != state.draft_seats):
                return False
            data = self._get("/lol-gameflow/v1/session")["gameData"]
            if state.draft_flow_id:
                return (_match_id(selection) == state.game_id
                        and _match_id(data) in (state.game_id, state.draft_flow_id)
                        and _current_draft(selection, data)
                        and self._connection is connection and self._last is state and active())
            ids = {_match_id(selection), _match_id(data)} - {""}
            return (ids == {state.game_id}
                    and _queue_compatible(data.get("queueId"), state.queue_id)
                    and _queue_compatible((data.get("queue") or {}).get("id"), state.queue_id)
                    and self._connection is connection and self._last is state and active())

        time.sleep(.8)
        if not current():
            return "unconfirmed"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            response = self._session.get(
                f"https://127.0.0.1:{connection.port}{_CHATS}/{room}/messages/{mid}",
                auth=("riot", connection.password), verify=False,
                timeout=(.3, .7), allow_redirects=False)
        try:
            if response.status_code in (404, 410):
                result = "missing"
            elif response.status_code == 200 and len(response.content) <= 32768:
                message = response.json()
                if not _own_chat_message(message, owner, room) or message.get("id") != mid:
                    return "unconfirmed"
                if message.get("isDeleted") is True or message.get("isRetracted") is True:
                    result = "missing"
                elif _same_report_body(message.get("body"), body):
                    result = "retained"
                else:
                    return "unconfirmed"
            else:
                return "unconfirmed"
        finally:
            response.close()
        return result if current() else "unconfirmed"

    def _profile_roster(self, session, data, state):
        """Resolve a missing localPlayer on mid-game startup without caching a second identity."""
        if (state.phase != "InProgress" or _match_id(data) != state.game_id
                or any(str(obj.get("gameType", "")).upper() in ("CUSTOM", "CUSTOM_GAME")
                       for obj in (session, data))):
            return ()
        if state.custom_game:
            # Small custom Mayhem rooms can omit gameData.localPlayer even
            # though both team rosters and playerChampionSelections are
            # complete. The current-summoner identity below is the only
            # permitted bridge. Never infer a player from team position.
            teams = (data.get("teamOne"), data.get("teamTwo"))
            if (state.queue_id != 3270 or
                    any(not isinstance(team, list) or not team
                        or len(team) >= 5
                        or not report_size_ok(state, len(team))
                        or not all(isinstance(row, dict) and _match_visible(row) for row in team)
                        for team in teams)):
                return ()
        elif (state.queue_id not in (2400, 2410)
              or any(obj.get("isCustomGame") for obj in (session, data))):
            return ()
        # Do not reinterpret an existing identity, a hidden player or a failed
        # same-game consistency check as permission to look up someone else.
        previous = self._last
        if (previous.game_id == state.game_id and
                (previous.match_seats or previous.queue_id not in (None, state.queue_id)
                 or previous.game_root != state.game_root)):
            return ()
        local = data.get("localPlayer")
        if local is None:
            local = {}
        if (not isinstance(local, dict) or not _match_visible(local)
                or any(local.get(k) for k in ("puuid", "summonerId", "obfuscatedPuuid", "obfuscatedSummonerId"))):
            return ()
        teams = (data.get("teamOne"), data.get("teamTwo"))
        if not all(isinstance(team, list) and team
                   and report_size_ok(state, len(team))
                   and all(isinstance(p, dict) and _match_visible(p) for p in team)
                   for team in teams):
            return ()
        scope = (state.game_root, state.game_id, state.queue_id)
        now = time.monotonic()
        if scope == self._profile_scope and now < self._profile_retry_at:
            return ()
        self._profile_scope, self._profile_retry_at = scope, now + 15.
        connection = self._connection
        try:
            profile = self._get(_CURRENT_SUMMONER)
            if not isinstance(profile, dict) or not _match_visible(profile):
                return ()
            me = _match_seat(profile)
            if (not (me.puuid or me.summoner_id)
                    or (profile.get("puuid") and not me.puuid)
                    or (profile.get("summonerId") and not me.summoner_id)):
                return ()
            if self._get("/lol-gameflow/v1/gameflow-phase") != "InProgress":
                return ()
            current = self._get("/lol-gameflow/v1/session")
            latest = current.get("gameData") if isinstance(current, dict) else None
            if (self._connection is not connection or self._last is not previous or not isinstance(latest, dict)
                    or _match_id(latest) != state.game_id
                    or any(current.get(k) != session.get(k) for k in ("isCustomGame", "gameType"))
                    or any(latest.get(k) != data.get(k) for k in (
                        "queue", "queueId", "isCustomGame", "gameType", "localPlayer",
                        "teamOne", "teamTwo", "playerChampionSelections"))):
                return ()
        except (_LCUError, KeyError):
            # An unavailable optional profile must not disconnect an otherwise healthy poll.
            return ()
        bound = dict(local, puuid=me.puuid, summonerId=me.summoner_id)
        return _match_roster(dict(data, localPlayer=bound), state, previous)

    def _disconnected(self) -> GameState:
        self._connection = None
        self._profile_scope = None
        previous = self._last
        # Keep a verified in-game snapshot while the game process itself is
        # still present.  The next successful poll is allowed to reattach it
        # to the same game ID.  If the process is gone or cannot be checked,
        # use the stricter clearing path below.
        if previous.in_game and previous.game_id and _game_process_running() is True \
                and (previous.match_seats or previous.opponent_seats):
            self._last = replace(previous, connected=False,
                                 error="客户端连接中断；保留局内阵容，等待重连")
            return self._last
        if previous.match_seats or previous.opponent_seats:
            self._last = replace(previous, match_seats=(), opponent_seats=())
        # A lost LCU connection is not evidence that the match has ended.
        if previous.in_game:
            running = _game_process_running()
            if running is False:
                now = time.monotonic()
                if self._game_missing_since is None:
                    self._game_missing_since = now
                # Require repeated absence across a grace period, so a brief
                # GameStart/reconnect process transition cannot clean item sets.
                elif now - self._game_missing_since >= 15:
                    self._last = GameState(game_root=previous.game_root,
                                           error="游戏进程已退出；等待客户端连接")
                    self._local_summoner = None
                    self._game_missing_since = None
                    return self._last
            else:
                self._game_missing_since = None
            return GameState(False, previous.phase, previous.hero_id, list(previous.team_ids),
                             previous.game_id, previous.queue_id, previous.is_hex, True,
                             previous.game_root, "客户端连接中断；保留局内状态，等待重连",
                             custom_game=previous.custom_game)
        return GameState(game_root=previous.game_root or self._preferred,
                         error="等待英雄联盟客户端；可手动选择英雄")

    def poll(self) -> GameState:
        if self._connection is None:
            self._connection = self._discover()
        if self._connection is None:
            return self._disconnected()
        try:
            phase = self._get("/lol-gameflow/v1/gameflow-phase")
            if not isinstance(phase, str) or not phase or len(phase) > 80:
                raise _LCUError("客户端阶段格式异常")
            try:
                session = self._get("/lol-gameflow/v1/session")
            except _LCUError:
                # None/Lobby can legitimately have no gameflow session.
                if phase in {"None", "Lobby", "Matchmaking", "ReadyCheck"}:
                    session = {}
                else:
                    raise
            if not isinstance(session, dict):
                raise _LCUError("客户端会话格式异常")
            game_data = session.get("gameData") or {}
            if not isinstance(game_data, dict):
                raise _LCUError("客户端会话格式异常")
            queue = game_data.get("queue") or {}
            queue_id = _queue_id(queue.get("id")) if isinstance(queue, dict) else None
            if queue_id is None:
                queue_id = _queue_id(game_data.get("queueId"))
            game_id = _match_id(game_data)
            previous = self._last
            # GameStart/Reconnect may omit both queue fields for a short
            # transition. Keep the already-bound queue only for this game ID.
            # An explicit unsupported queue remains authoritative.
            queue_missing = (queue_id is None
                             and (not isinstance(queue, dict) or queue.get("id") is None)
                             and game_data.get("queueId") is None)
            if (queue_missing and game_id and previous.game_id == game_id
                    and previous.in_game and previous.queue_id is not None):
                queue_id = previous.queue_id
            custom_game = phase in IN_GAME_PHASES and _custom_match(
                session, game_data, queue_id, previous, self._connection.root)
            if custom_game:
                queue_id = 3270
            entering_selection = phase == "ChampSelect" and self._last.phase != "ChampSelect"
            if entering_selection:
                self._generation += 1
                self._local_summoner = None
            if not game_id and phase in {"ChampSelect", *IN_GAME_PHASES}:
                game_id = self._last.game_id if self._last.phase in {"ChampSelect", *IN_GAME_PHASES} else ""
                game_id = game_id or f"local-{self._generation}"
            if (queue_missing and game_id and previous.game_id == game_id
                    and previous.in_game and previous.queue_id is not None):
                queue_id = previous.queue_id
            same_match = (game_id == self._last.game_id and bool(game_id)) or (
                phase in IN_GAME_PHASES and self._last.phase == "ChampSelect"
                and self._last.game_id.startswith("local-"))
            if not same_match:
                self._local_summoner = None
            hero_id = self._last.hero_id if same_match else None
            team_ids = list(self._last.team_ids) if same_match else []
            bench_ids = []
            draft_flow_id = ""
            if phase == "ChampSelect":
                selection = self._get("/lol-champ-select/v1/session")
                if not isinstance(selection, dict) or not isinstance(selection.get("myTeam", []), list):
                    raise _LCUError("选人状态格式异常")
                selection_queue_id = _queue_id(selection.get("queueId"))
                # In custom rooms the gameflow summary can still describe the
                # previous room.  A bounded custom roster with the Hextech
                # queue marker is authoritative for the current selection.
                selection_custom_room = bool(
                    selection.get("isCustomGame") is True
                    and _queue_id(selection.get("queueId")) in (None, 3270)
                    and selection.get("benchEnabled") is True
                    and 1 <= len(selection["myTeam"]) <= 5
                )
                if selection_custom_room:
                    queue_id = selection_queue_id
                    if _match_id(selection):
                        game_id = _match_id(selection)
                if queue_id is None:
                    queue_id = selection_queue_id
                if (not selection_custom_room and selection_queue_id is None
                        and self._last.phase == "ChampSelect" and self._last.game_id
                        and (not _draft_room(selection) or not self._last.draft_room
                             or _draft_room(selection) == self._last.draft_room)):
                    # Keep the active draft identity while LCU omits both
                    # queue fields for a poll.  A room/game change clears the
                    # controller snapshot separately.
                    game_id = self._last.game_id
                if not _match_id(game_data) and _match_id(selection):
                    game_id = _match_id(selection)
                # A dated, active five-player selection owns its own room.
                # Do not discard both badges and F6 just because the separate
                # gameflow summary still describes the preceding room.
                if (_match_id(game_data) and not session.get("isCustomGame")
                        and ((_match_id(selection) and _match_id(selection) != game_id)
                             or not _queue_compatible(selection.get("queueId"), queue_id)
                             or not _queue_compatible(game_data.get("queueId"), queue_id))
                        and _current_draft(selection, game_data)):
                    draft_flow_id = _match_id(game_data)
                    game_id, queue_id = _match_id(selection), _queue_id(selection.get("queueId"))
                # Some client versions serialize a cell number as a string.
                # Zero is a valid seat, unlike a champion ID of zero.
                local_cell = str(selection.get("localPlayerCellId"))
                bench = selection.get("benchChampions")
                if selection.get("benchEnabled") is not False and isinstance(bench, list):
                    bench_ids = list(dict.fromkeys(
                        hid for slot in bench[:30] if isinstance(slot, dict)
                        and (hid := _positive_id(slot.get("championId")))))
                local_rows = []
                hero_id, team_ids = None, []
                for player in selection.get("myTeam", []):
                    if not isinstance(player, dict):
                        continue
                    selected = _positive_id(player.get("championId"))
                    if selected:
                        team_ids.append(selected)
                    if local_cell.isascii() and local_cell.isdigit() and str(player.get("cellId")) == local_cell:
                        local_rows.append(player)
                self._local_summoner = None
                if len(local_rows) == 1:
                    hero_id = _positive_id(local_rows[0].get("championId"))
                    self._local_summoner = _positive_id(local_rows[0].get("summonerId"))
                elif not local_rows and isinstance(game_data.get("localPlayer"), dict):
                    hero_id = _positive_id(game_data["localPlayer"].get("championId"))
            elif phase in IN_GAME_PHASES:
                # Some versions expose the local champion directly; otherwise
                # carry the confirmed champ-select ID through the same match.
                local = game_data.get("localPlayer")
                if isinstance(local, dict):
                    hero_id = _positive_id(local.get("championId")) or hero_id
                rows = game_data.get("playerChampionSelections") or []
                if isinstance(rows, list) and self._local_summoner:
                    for player in rows:
                        if isinstance(player, dict) and _positive_id(player.get("summonerId")) == self._local_summoner:
                            hero_id = _positive_id(player.get("championId")) or hero_id
            else:
                hero_id, team_ids = None, []
                self._local_summoner = None
            # A custom champion-select can expose an empty queue id for a few
            # polls.  The explicit custom marker and the bounded champion
            # roster are enough to classify that room as Hextech without
            # borrowing state from another queue.
            custom_draft_candidate = selection_custom_room if phase == "ChampSelect" else False
            result = GameState(True, phase, hero_id, team_ids, game_id, queue_id,
                               queue_id in HEX_QUEUES or custom_draft_candidate,
                               phase in IN_GAME_PHASES,
                               self._connection.root, "", bench_ids,
                               custom_game=custom_game or custom_draft_candidate)
            confirmed_queue = (result.is_hex and isinstance(queue, dict)
                               and _queue_compatible(queue.get("id"), queue_id)
                               and _queue_compatible(game_data.get("queueId"), queue_id))
            if phase == "ChampSelect":
                result.draft_flow_id = draft_flow_id
                confirmed_queue = confirmed_queue or bool(draft_flow_id)
                matches = (not (_match_id(selection) and _match_id(selection) != game_id)
                           and _queue_compatible(selection.get("queueId"), queue_id))
                if selection.get("isSpectating") is True:
                    result.draft_issue = "draft_spectating"
                elif ((matches and (result.is_hex or queue_id is None))
                      or (not session.get("isCustomGame") and _current_draft(selection, game_data, display_only=True))):
                    result.draft_slots = DraftSlots.from_selection(selection)
                if result.is_hex and selection.get("isSpectating") is not True:
                    result.custom_game = result.custom_game or (
                        confirmed_queue and matches and queue_id == 3270
                        and selection.get("isCustomGame") is True)
                    result.draft_room = _draft_room(selection)
                    if confirmed_queue and matches:
                        seats = _draft_seats(selection, result)
                        if result.draft_room:
                            result.draft_seats = seats
                        if (seats and hero_id and (_match_id(game_data) or _match_id(selection))
                                and len({s.hero for s in seats if s.hero}) == len(seats)):
                            result.match_seats = seats
                    if _match_id(selection) and _match_id(selection) != game_id:
                        result.draft_issue = "draft_id_conflict"
                    elif not confirmed_queue or not matches:
                        result.draft_issue = "draft_queue_conflict"
                    elif not result.draft_room:
                        result.draft_issue = "draft_wait_room"
                    elif not result.draft_seats:
                        result.draft_issue = "draft_wait_seats"
                    elif draft_flow_id:
                        result.draft_issue = "draft_current"
            elif phase in IN_GAME_PHASES and confirmed_queue and _match_id(game_data):
                result.match_seats = _match_roster(game_data, result, self._last)
                if not result.match_seats:
                    result.match_seats = self._profile_roster(session, game_data, result)
                if not session.get("isSpectating"):
                    result.opponent_seats = _opponent_roster(game_data, result)
                # Keep a previously confirmed same-game roster through a
                # short client field delay.  This is deliberately after all
                # current-data resolvers, so fresh complete data always wins.
                if (not result.match_seats or not result.opponent_seats) and _can_retain_live_roster(
                        self._last, result, game_data):
                    if not result.match_seats:
                        result.match_seats = self._last.match_seats
                    if not result.opponent_seats:
                        result.opponent_seats = self._last.opponent_seats
            self._last = result
            self._game_missing_since = None
            return result
        except (_LCUError, TypeError, ValueError, KeyError):
            return self._disconnected()
