"""Local configuration and resource locations; no credentials or telemetry."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from .data import atomic_json


def resources() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return base / "resources"


def state_dir() -> Path:
    # Try the per-user directory, then a portable location. Managed or restricted
    # Windows sessions can refuse AppData even though the EXE directory is writable.
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    candidates = [Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "HaikesiPure", base / "user_data"]
    for path in candidates:
        try:
            path.mkdir(parents=True, exist_ok=True)
            # Some redirected Windows folders accept new files but reject the
            # same-directory replace used by settings, cache and calibration.
            probes = []
            try:
                for suffix in (".json", ".json.tmp"):
                    with tempfile.NamedTemporaryFile(dir=path, prefix=".haikesi-", suffix=suffix,
                                                     delete=False) as probe:
                        probes.append(Path(probe.name))
                        probe.write(b"{}")
                os.replace(probes[1], probes[0])
            finally:
                for probe_path in probes:
                    probe_path.unlink(missing_ok=True)
            return path
        except OSError:
            continue
    raise PermissionError("无法保存本地状态，请将助手放到可写文件夹后启动。")


DEFAULTS = {"auto_update": True, "game_root": "", "manual_hero": "",
            "manual_mode": False, "paused": False}
OPTIONAL_DEFAULTS = {"auto_accept": True}


class Settings:
    def __init__(self, directory: Path):
        self.path = directory / "settings.json"
        self.values = dict(DEFAULTS)
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k, default in {**DEFAULTS, **OPTIONAL_DEFAULTS}.items():
                    value = loaded.get(k)
                    if type(value) is not type(default):
                        continue
                    if k == "manual_hero" and not (value.isascii() and value.isdigit() and 1 <= len(value) <= 10):
                        continue
                    if k == "game_root" and value and ("\0" in value or not Path(value).is_absolute()):
                        continue
                    self.values[k] = value
        except (OSError, ValueError):
            pass
        # Mode override must be intentionally re-enabled each launch.
        self.values["manual_mode"] = False

    def get(self, key):
        if key in self.values:
            return self.values[key]
        if key in OPTIONAL_DEFAULTS:
            return OPTIONAL_DEFAULTS[key]
        raise KeyError(key)

    def set(self, key, value):
        if key not in DEFAULTS and key not in OPTIONAL_DEFAULTS:
            raise KeyError(key)
        self.values[key] = value
        atomic_json(self.path, self.values)


def percent(value) -> str:
    return "—" if value is None else f"{value * 100:.2f}%"


def data_date(metadata: dict) -> str:
    date = metadata.get("stat_date") or "未提供日期"
    if metadata.get("date_basis") == "request":
        date += "（请求日期）"
    return date
