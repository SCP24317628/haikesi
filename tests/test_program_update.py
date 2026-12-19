"""No real network, user folders, Windows launches or desktop interaction."""
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import threading
import time
from unittest.mock import Mock

import pytest

from haikesi import program_update as auto, updater as up


BODY = b"isolated fixture"
NEW = up.Release("99.2.1", len(BODY), hashlib.sha256(BODY).hexdigest())


@pytest.fixture
def checker(tmp_path, monkeypatch):
    monkeypatch.setattr(auto, "QTimer", Mock())
    monkeypatch.setattr(auto, "QApplication", SimpleNamespace(
        activeModalWidget=lambda: None, activePopupWidget=lambda: None))
    monkeypatch.setattr(auto.QMessageBox, "question",
                        Mock(return_value=auto.QMessageBox.StandardButton.No))
    monkeypatch.setattr(up, "_game_running", lambda: False)
    monkeypatch.setattr(up, "check_latest", Mock(return_value=NEW))
    monkeypatch.setattr(up, "cached_setup", Mock(return_value=None))
    monkeypatch.setattr(up, "download", Mock(return_value=tmp_path / up.SETUP))
    view = Mock(options={"auto_program_update": True}, quitting=False)
    view.isMinimized.return_value = True
    state = SimpleNamespace(in_game=False, phase="Lobby")
    c = SimpleNamespace(directory=tmp_path, view=view, offline=False, state=state,
                        observed_state=state, observed_at=time.monotonic(), stop=threading.Event(),
                        updating=False, builds_busy=False)
    return auto.ProgramUpdate(c)


def poll_until(checker, condition):
    end = time.monotonic() + 3
    while not condition():
        assert time.monotonic() < end
        checker.poll()
        time.sleep(.01)


@pytest.mark.parametrize("phase", ["ChampSelect", "ReadyCheck", "Matchmaking", "InProgress", "Reconnect"])
def test_busy_start_never_interrupts_this_session(checker, phase):
    c = checker.controller
    c.state.phase = phase
    up.cached_setup.return_value = c.directory / up.SETUP
    checker.start()
    poll_until(checker, lambda: checker.staged)
    c.state.phase = "Lobby"
    checker.poll()
    assert not checker.handoff
    up.download.assert_not_called()
    c.view.quit_app.assert_not_called()


def test_two_launches_check_twice_download_once_restart_once(checker):
    checker.start()
    checker.start()
    poll_until(checker, lambda: checker.staged)
    c = checker.controller
    checker.start()
    checker.poll()
    assert not checker.handoff and not checker.active
    c.view.quit_app.assert_not_called()
    up.check_latest.assert_called_once()
    up.cached_setup.return_value = c.directory / up.SETUP
    second = auto.ProgramUpdate(c)
    auto.QMessageBox.question.return_value = auto.QMessageBox.StandardButton.Yes
    second.start()
    poll_until(second, lambda: second.handoff)
    second.poll()
    assert second.handoff == (c.directory / up.SETUP, NEW, True)
    assert up.check_latest.call_count == 2
    up.download.assert_called_once()
    c.view.quit_app.assert_called_once()


def test_fresh_download_asks_before_exit_and_reject_keeps_no_path(checker):
    checker.start()
    poll_until(checker, lambda: auto.QMessageBox.question.called)
    assert not checker.handoff and not checker.active
    assert not checker.controller.view.quit_app.called
    prompt = auto.QMessageBox.question.call_args.args
    assert prompt[1] == "海克斯助手有新版本"
    assert NEW.number in prompt[2] and "重启助手安装" in prompt[2]
    assert str(checker.controller.directory) not in checker.view.program_status.setText.call_args.args
    assert "稍后" in checker.view.program_status.setText.call_args.args[0]


def test_fresh_download_confirmation_sets_handoff_and_quits(checker):
    auto.QMessageBox.question.return_value = auto.QMessageBox.StandardButton.Yes
    checker.start()
    poll_until(checker, lambda: checker.handoff)
    assert checker.handoff == (checker.controller.directory / up.SETUP, NEW, True)
    checker.controller.view.quit_app.assert_called_once()


@pytest.mark.parametrize("busy", ["late", "modal", "stale", "data", "running"])
def test_cached_only_during_safe_startup(checker, busy, monkeypatch):
    c = checker.controller
    up.cached_setup.return_value = c.directory / up.SETUP
    checker.start()
    if busy == "late":
        checker.started -= 11
    elif busy == "modal":
        monkeypatch.setattr(auto.QApplication, "activeModalWidget", lambda: True)
    elif busy == "stale":
        c.observed_at -= 10
    elif busy == "running":
        monkeypatch.setattr(up, "_game_running", lambda: True)
    else:
        c.updating = True
    poll_until(checker, lambda: checker.staged)
    assert not checker.handoff and not checker.active
    c.view.quit_app.assert_not_called()


def test_network_lag_does_not_block_start_or_force_exit(checker):
    gate = threading.Event()
    up.check_latest.side_effect = lambda token: NEW if gate.wait(3) else None
    before = time.monotonic()
    checker.start()
    checker.started -= 11
    checker.poll()
    assert checker.active and checker.slow and time.monotonic()-before < 1
    checker.view.quit_app.assert_not_called()
    gate.set()
    poll_until(checker, lambda: checker.staged)
    checker.view.quit_app.assert_not_called()


@pytest.mark.parametrize("case", ["disabled", "offline", "current", "network", "bad_package", "cancel"])
def test_failure_or_opt_out_never_restarts(checker, case):
    if case == "disabled":
        checker.view.options["auto_program_update"] = False
    if case == "offline":
        checker.controller.offline = True
    if case == "current":
        up.check_latest.return_value = up.Release("1.0.0", 1, "a"*64)
    if case == "network":
        up.check_latest.side_effect = OSError()
    if case == "bad_package":
        up.download.side_effect = up.UpdateError("hash")
    if case == "cancel":
        checker.controller.observed_state = None
        up.cached_setup.return_value = checker.controller.directory / up.SETUP
    checker.start()
    if case == "cancel":
        poll_until(checker, lambda: checker.ready)
        checker.view.options["auto_program_update"] = False
    poll_until(checker, lambda: not checker.active)
    if case in ("offline", "disabled"):
        up.check_latest.assert_not_called()
    checker.view.quit_app.assert_not_called()
    assert not checker.handoff


def test_manual_download_does_not_exit(checker):
    checker.stage(NEW.number)
    checker.poll()
    assert checker.staged and not checker.handoff
    checker.view.quit_app.assert_not_called()
    up.check_latest.assert_not_called()


@pytest.mark.parametrize("level", [0x2000, 0x3000])
def test_install_path_cache_and_integrity_at_handoff(tmp_path, monkeypatch, level):
    app = tmp_path.resolve() / "原始 目录"
    app.mkdir()
    monkeypatch.setattr(up, "installed_dir", lambda: app)
    monkeypatch.setattr(up, "integrity", lambda: level)
    monkeypatch.setattr(up, "safe_label", lambda p: p.is_relative_to(app))
    monkeypatch.setattr(up, "_pe_versions", lambda _: [(99, 2, 1, 0)] * 2)
    monkeypatch.setattr(up, "_read_lock", lambda _: nullcontext())
    monkeypatch.setattr(up, "_game_running", lambda: False)
    monkeypatch.setattr(up, "_stream", lambda _: [BODY])
    shell = Mock()
    environment = {}
    shell.side_effect = lambda *args, **kwargs: environment.update(
        {key: os.environ.get(key) for key in ("TEMP", "TMP")})
    monkeypatch.setattr(up.os, "startfile", shell, raising=False)
    old_environment = {key: os.environ.get(key) for key in ("TEMP", "TMP")}
    path = up.download(NEW, None, lambda *_: None)
    assert path.parent.parent == app / "update"
    assert up.cached_setup(NEW, None) == path
    up.launch_upgrade(path, NEW, True)
    args, kw = shell.call_args
    assert Path(args[0]) == path and args[1] == "open"
    assert f'"/DIR={app}"' in kw["arguments"] and "/HAIKESIMIN=1" in kw["arguments"]
    assert "/NORESTART" in kw["arguments"] and "/SILENT" in kw["arguments"]
    assert Path(environment["TEMP"]) == app / "update" / "installer-temp"
    assert Path(environment["TMP"]) == app / "update" / "installer-temp"
    assert {key: os.environ.get(key) for key in ("TEMP", "TMP")} == old_environment
    monkeypatch.setattr(up, "_game_running", lambda: True)
    with pytest.raises(up.UpdateError):
        up.launch_upgrade(path, NEW, False)
    monkeypatch.setattr(up, "_game_running", lambda: False)
    path.write_bytes(b"x"*len(BODY))
    assert up.cached_setup(NEW, None) is None
    with pytest.raises(up.UpdateError):
        up.launch_upgrade(path, NEW, False)
    with pytest.raises(up.UpdateError):
        up.launch_upgrade(tmp_path / up.SETUP, NEW, False)
    shell.assert_called_once()
