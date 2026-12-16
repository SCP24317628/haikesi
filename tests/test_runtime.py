import os
from pathlib import Path
from unittest.mock import patch

from haikesi.runtime import Settings, state_dir


def test_invalid_migrated_settings_cannot_break_startup(tmp_path):
    import json
    bad = {"game_root": ["old machine"], "hotkey": "Finvalid", "manual_hero": {},
           "auto_update": "false", "manual_mode": True, "paused": True}
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    settings = Settings(tmp_path)
    assert "hotkey" not in settings.values and settings.get("game_root") == ""
    assert settings.get("auto_update") and settings.get("paused")
    assert settings.get("manual_hero") == "" and not settings.get("manual_mode")
    assert json.loads(path.read_bytes()) == bad


def test_valid_migrated_settings_and_non_ascii_location(tmp_path):
    import json
    home = tmp_path / "便携版 换机"
    home.mkdir()
    data = dict(game_root=str(home), hotkey="F9", manual_hero="51", auto_update=False,
                paused=False, manual_mode=True)
    (home / "settings.json").write_text(json.dumps(data), encoding="utf-8")
    settings = Settings(home)
    assert json.loads(settings.path.read_bytes()) == data
    data.pop("hotkey")
    assert settings.values == dict(data, manual_mode=False)
    settings.set("paused", True)
    assert Settings(home).values == dict(data, manual_mode=False, paused=True)
    assert "hotkey" not in json.loads(settings.path.read_bytes())


def test_fallback_when_appdata_creates_but_cannot_replace(tmp_path, monkeypatch):
    local = tmp_path / "local"
    folder = local / "HaikesiPure"
    folder.mkdir(parents=True)
    settings = folder / "settings.json"
    settings.write_bytes(b"original")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr("haikesi.runtime.sys.frozen", True, raising=False)
    monkeypatch.setattr("haikesi.runtime.sys.executable", str(tmp_path / "app" / "Haikesi.exe"))
    replace = os.replace

    def restricted(src, dst):
        if Path(dst).parent == folder:
            assert Path(src).is_file() and Path(dst).is_file()
            raise OSError(17, "Cannot replace on redirected volume")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", restricted)
    path = state_dir()
    assert path == tmp_path / "app" / "user_data"
    assert list(folder.iterdir()) == [settings] and settings.read_bytes() == b"original"
    assert not list(path.iterdir())


def test_state_directory_falls_back_if_appdata_refuses_write(tmp_path, monkeypatch):
    denied = tmp_path / "denied"
    portable = tmp_path / "app"
    portable.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(denied))
    monkeypatch.setattr("haikesi.runtime.sys.frozen", True, raising=False)
    monkeypatch.setattr("haikesi.runtime.sys.executable", str(portable / "Haikesi.exe"))
    real_mkdir = Path.mkdir
    def mkdir(path, *args, **kwargs):
        if denied in path.parents or path == denied:
            raise PermissionError("restricted AppData")
        return real_mkdir(path, *args, **kwargs)
    with patch.object(Path, "mkdir", mkdir):
        assert state_dir() == portable / "user_data"


def test_readonly_both_paths_has_actionable_message(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with patch.object(Path, "mkdir", side_effect=PermissionError):
        import pytest
        with pytest.raises(PermissionError, match="可写文件夹"):
            state_dir()
