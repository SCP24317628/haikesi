"""Read-only, loopback-only League Client state discovery.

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

HEX_QUEUES = frozenset({2400, 2410, 3270})
LCU_ROUTES = frozenset({
    "/lol-gameflow/v1/session",
    "/lol-gameflow/v1/gameflow-phase",
    "/lol-champ-select/v1/session",
})
IN_GAME_PHASES = frozenset({"GameStart", "InProgress", "Reconnect"})
_CLIENT_NAMES = {"leagueclient.exe", "leagueclientux.exe", "leagueclientuxrender.exe"}
_AUTH_CLIENT_NAMES = frozenset({"leagueclient.exe", "leagueclientux.exe"})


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
    raw = matches[0].get("rawChampionName")
    prefix = "game_character_displayname_"
    if not isinstance(raw, str) or not raw.startswith(prefix):
        return None
    alias = raw[len(prefix):].casefold()
    ids = [hid for hid, hero in heroes.items()
           if alias and str(hero.get("alias", "")).casefold() == alias]
    return ids[0] if len(ids) == 1 else None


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

    def close(self) -> None:
        self._connection = None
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
        if route not in LCU_ROUTES or self._connection is None:
            raise _LCUError("本地客户端请求未允许")
        connection = self._connection
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", InsecureRequestWarning)
                response = self._session.get(
                    f"https://127.0.0.1:{connection.port}{route}",
                    auth=("riot", connection.password), verify=False,
                    timeout=(0.7, 1.2), allow_redirects=False,
                )
            try:
                if response.status_code != 200 or len(response.content) > 4 * 1024 * 1024:
                    raise _LCUError("本地客户端状态暂不可用")
                return response.json()
            finally:
                response.close()
        except (requests.RequestException, ValueError, OSError):
            raise _LCUError("本地客户端连接失败") from None

    def _disconnected(self) -> GameState:
        self._connection = None
        previous = self._last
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
                             previous.game_root, "客户端连接中断；保留局内状态，等待重连")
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
            game_id = _positive_id(game_data.get("gameId")) or ""
            entering_selection = phase == "ChampSelect" and self._last.phase != "ChampSelect"
            if entering_selection:
                self._generation += 1
                self._local_summoner = None
            if not game_id and phase in {"ChampSelect", *IN_GAME_PHASES}:
                game_id = self._last.game_id if self._last.phase in {"ChampSelect", *IN_GAME_PHASES} else ""
                game_id = game_id or f"local-{self._generation}"
            same_match = (game_id == self._last.game_id and bool(game_id)) or (
                phase in IN_GAME_PHASES and self._last.phase == "ChampSelect"
                and self._last.game_id.startswith("local-"))
            if not same_match:
                self._local_summoner = None
            hero_id = self._last.hero_id if same_match else None
            team_ids = list(self._last.team_ids) if same_match else []
            bench_ids = []
            if phase == "ChampSelect":
                selection = self._get("/lol-champ-select/v1/session")
                if not isinstance(selection, dict) or not isinstance(selection.get("myTeam", []), list):
                    raise _LCUError("选人状态格式异常")
                if queue_id is None:
                    queue_id = _queue_id(selection.get("queueId"))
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
            result = GameState(True, phase, hero_id, team_ids, game_id, queue_id,
                               queue_id in HEX_QUEUES, phase in IN_GAME_PHASES,
                               self._connection.root, "", bench_ids)
            self._last = result
            self._game_missing_since = None
            return result
        except (_LCUError, TypeError, ValueError, KeyError):
            return self._disconnected()
