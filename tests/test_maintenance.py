"""Offline release, privacy and offscreen maintenance tests. No real installer is launched."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from haikesi import maintenance as ui, updater as up

CONTENT = b"test bytes only"
RELEASE = up.Release("99.12.1", len(CONTENT), hashlib.sha256(CONTENT).hexdigest(), "<b>text</b>")


def metadata():
    return {"draft": False, "prerelease": False, "tag_name": "v99.12.1",
            "html_url": up.HOME + "/tag/v99.12.1",
            "assets": [{"name": up.SETUP, "state": "uploaded", "size": RELEASE.size,
                        "digest": "sha256:" + RELEASE.sha256, "browser_download_url": RELEASE.url}]}


@pytest.mark.parametrize("bad", ["0.01.1", "1.2", "v2.3.4", "1.2.3-rc", "01.2.3", "65536.2.3", None, True])
def test_version_is_strict(bad):
    with pytest.raises(up.UpdateError):
        up.version(bad)


@pytest.mark.parametrize("field,value", [
    ("draft", True), ("prerelease", True), ("tag_name", "v1.2.3-rc"),
    ("html_url", "https://github.com/SCP24317628/other/releases/tag/v99.12.1"),
    ("browser_download_url", RELEASE.url + "?ref=other"), ("state", "open"),
    ("digest", ""), ("digest", "md5:" + "a"*64), ("size", True),
    ("size", -1), ("size", up.MAX_SIZE + 1), ("name", "another.exe")])
def test_release_origin_and_metadata(field, value):
    payload = metadata()
    (payload if field in payload else payload["assets"][0])[field] = value
    with pytest.raises(up.UpdateError):
        up.parse_release(payload)


def test_latest_is_bounded(monkeypatch):
    body = metadata()
    monkeypatch.setattr(up, "_stream", lambda url, metadata: [json.dumps(body).encode()])
    assert up.check_latest().newer and up.check_latest().url == RELEASE.url
    body["assets"] *= 2
    with pytest.raises(up.UpdateError):
        up.check_latest()
    monkeypatch.setattr(up, "_stream", lambda url, metadata: [b"a"*2_000_001])
    with pytest.raises(up.UpdateError):
        up.check_latest()
    monkeypatch.setattr(up, "_stream", Mock(side_effect=requests.Timeout("private URL")))
    with pytest.raises(up.UpdateError) as err:
        up.check_latest()
    assert "private URL" not in str(err.value)


@pytest.mark.parametrize("destination,allowed", [
    ("http://release-assets.githubusercontent.com/a", False),
    ("https://release-assets.githubusercontent.com.evil.example/a", False),
    ("https://github.com/other", False),
    ("https://release-assets.githubusercontent.com/a", True)])
def test_download_redirects_and_no_credentials(monkeypatch, destination, allowed):
    calls = []

    def get(session, url, **options):
        assert session.trust_env is False
        assert "Authorization" not in session.headers and not session.cookies
        assert options["allow_redirects"] is False
        calls.append(url)
        response = requests.Response()
        response._content_consumed = True
        response._content = b"test"
        response.status_code = 200 if len(calls) > 1 else 302
        response.headers["Location"] = destination
        return response
    monkeypatch.setattr(requests.Session, "get", get)
    if allowed:
        assert list(up._stream(RELEASE.url)) == [b"test"]
        assert calls == [RELEASE.url, destination]
    else:
        with pytest.raises(up.UpdateError):
            list(up._stream(RELEASE.url))
        assert calls == [RELEASE.url]


@pytest.fixture
def fixture_root(tmp_path, monkeypatch):
    root = tmp_path / "updates"
    root.mkdir()
    monkeypatch.setattr(up, "update_root", lambda: root)
    monkeypatch.setattr(up, "safe_label", lambda path: True)
    monkeypatch.setattr(up, "_stream", lambda url: [CONTENT[:4], CONTENT[4:]])
    return root


def test_download_validation_and_tamper(fixture_root, monkeypatch):
    versions = [up.version(RELEASE.number) + (0,)] * 2
    monkeypatch.setattr(up, "_pe_versions", lambda path: versions)
    progress = Mock()
    path = up.download(RELEASE, threading.Event(), progress)
    assert path.name == up.SETUP and path.read_bytes() == CONTENT
    assert list(path.parent.iterdir()) == [path]
    progress.assert_called_with(RELEASE.size, RELEASE.size)
    if os.name == "nt":
        assert b"ZoneId=3" in Path(str(path) + ":Zone.Identifier").read_bytes()
    up.verify_download(path, RELEASE)
    versions[1] = (0, 0, 0, 0)
    with pytest.raises(up.UpdateError, match="产品版本"):
        up.verify_download(path, RELEASE)
    path.write_bytes(b"x"*len(CONTENT))
    with pytest.raises(up.UpdateError, match="SHA-256"):
        up.verify_download(path, RELEASE)
    with pytest.raises(up.UpdateError, match="降级"):
        up.verify_download(path, replace(RELEASE, number="0.0.1"))


def test_cancellation_discards_only_own_temporary_setup(fixture_root, monkeypatch):
    monkeypatch.setattr(up, "_pe_versions", lambda path: [(99, 12, 1, 0)] * 2)
    setup = up.download(RELEASE, threading.Event(), Mock())
    other = setup.parent / "other.txt"
    other.write_text("keep")
    up.discard_download(other)
    up.discard_download(setup)
    assert other.read_text() == "keep" and not setup.exists()


@pytest.mark.parametrize("mode", ["oversize", "cancel", "undersize", "bad_pe", "tamper", "no_space"])
def test_failed_download_leaves_no_executable(fixture_root, monkeypatch, mode):
    cancel = threading.Event()
    release = RELEASE
    if mode == "oversize":
        release = replace(RELEASE, size=1)
    elif mode == "undersize":
        release = replace(RELEASE, size=70)
    elif mode == "tamper":
        release = replace(RELEASE, sha256="a"*64)
    elif mode == "no_space":
        monkeypatch.setattr(up.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pytest.raises(up.UpdateError):
        up.download(release, cancel, lambda *_: cancel.set() if mode == "cancel" else None)
    assert not list(fixture_root.iterdir())


@pytest.mark.parametrize("level", [None, 0, 0x1000, 0x3000])
def test_permissions_fail_closed(monkeypatch, level):
    monkeypatch.setattr(up, "integrity", lambda: level)
    with pytest.raises(up.UpdateError):
        up.update_root()


def test_installer_helper_rechecks_before_interactive_launch(fixture_root, monkeypatch):
    import psutil
    folder = fixture_root / "setup-abc12345"
    folder.mkdir()
    path = folder / up.SETUP
    path.write_bytes(CONTENT)
    monkeypatch.setattr(psutil, "pid_exists", lambda _: False)
    request = json.dumps([os.getppid(), folder.name, RELEASE.number, RELEASE.sha256])
    monkeypatch.setattr(up, "check_latest", lambda: RELEASE)
    monkeypatch.setattr(up, "_pe_versions", lambda _: [(99, 12, 1, 0)]*2)
    opened = Mock()
    monkeypatch.setattr(os, "startfile", opened, raising=False)
    monkeypatch.setattr(up, "_game_running", Mock(side_effect=[False, True]))
    with pytest.raises(up.UpdateError, match="对局"):
        up._install(request)
    opened.assert_not_called()
    monkeypatch.setattr(up, "_game_running", lambda: False)
    with pytest.raises(up.UpdateError):
        up._install(request.replace(folder.name, "../other"))
    with pytest.raises(up.UpdateError):
        up._install(request.replace(RELEASE.sha256, "1"*64))
    opened.assert_not_called()
    up._install(request)
    opened.assert_called_once_with(str(path), "open", cwd=str(folder))
    path.write_bytes(b"x"*len(CONTENT))
    with pytest.raises(up.UpdateError):
        up._install(request)
    assert opened.call_count == 1


def test_locked_installer_cannot_change_during_verification(tmp_path):
    path = tmp_path / up.SETUP
    path.write_bytes(CONTENT)
    with up._read_lock(path):
        assert path.read_bytes() == CONTENT
        with pytest.raises(PermissionError):
            path.write_bytes(b"replacement")
    assert path.read_bytes() == CONTENT


def test_report_never_copies_untrusted_fields(tmp_path):
    sensitive = "PRIVATE_DATA_748"
    (tmp_path / "update.log").write_text(sensitive)
    (tmp_path / "screenshot.png").write_bytes(sensitive.encode())
    status = SimpleNamespace(code=sensitive, message=sensitive, warnings=(sensitive,),
                             allowed=sensitive, safe_details=lambda: {"account": sensitive})
    settings = {"game_root": str(tmp_path / sensitive), "password": sensitive}
    paths = [ui.export_feedback(tmp_path, settings=settings, capture_status=status) for _ in range(2)]
    assert paths[0] != paths[1]
    with zipfile.ZipFile(paths[0]) as archive:
        assert archive.namelist() == ["environment.json"]
        raw = archive.read("environment.json").decode()
        assert sensitive not in raw and tmp_path.name not in raw
        report = json.loads(raw)
        assert report["network_involved"] is False
        assert report["capture"] == {"code": "UNKNOWN", "allowed": False, "target_integrity": "未知"}
        assert "游戏目录" in ui.describe(report)
    assert not up.read_update_log(tmp_path)


def test_local_log_uses_enumerated_events_only(tmp_path):
    up.append_log(tmp_path, "check")
    up.append_log(tmp_path, "https://example.invalid/private")
    up.append_log(tmp_path, "download", "0.0.0\nprivate")
    up.append_log(tmp_path, "cancel")
    assert len(up.read_update_log(tmp_path)) == 2
    assert "private" not in (tmp_path / "update.log").read_text(encoding="utf-8")


def test_offscreen_update_ui(tmp_path):
    proc = subprocess.run([sys.executable, "-B", "-m", "tests.test_maintenance", str(tmp_path)],
                          env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
                          cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")


def run_ui(directory):
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication([])
    parent = QWidget()
    parent.controller = SimpleNamespace(updating=False, builds_busy=False, capture_diagnostic=None)
    busy = threading.Event()
    quit_cb = Mock()
    check_gate = threading.Event()
    calls = []

    def check(token):
        assert threading.current_thread() is not threading.main_thread()
        calls.append("check")
        assert check_gate.wait(3)
        return RELEASE

    def download(release, cancel, progress):
        assert threading.current_thread() is not threading.main_thread()
        calls.append("download")
        progress(1, 2)
        return directory / up.SETUP

    up.check_latest = check
    up.download = download
    up.schedule_install = lambda path, release: calls.append("install")

    def wait_for(predicate):
        deadline = time.monotonic() + 4
        while not predicate():
            assert time.monotonic() < deadline
            app.processEvents()
            time.sleep(.01)

    def dialog(offline):
        d = ui.MaintenanceDialog(parent, None, directory, {}, busy.is_set, quit_cb, offline)
        d.show()
        wait_for(lambda: not d._task)
        assert "游戏目录" in d.output.toPlainText()
        return d

    offline = dialog(True)
    assert not offline.action.isEnabled()
    offline.check_update()
    offline.save_feedback()
    wait_for(lambda: not offline._task)
    assert list((directory / "feedback").glob("*.zip"))
    offline.close()
    d = dialog(False)
    parent.controller.updating = True
    d.action.click()
    parent.controller.updating = False
    assert not calls and "暂停" in d.status.text()
    d.action.click()
    wait_for(lambda: calls == ["check"])
    assert not d.action.isEnabled()
    busy.set()
    wait_for(lambda: "暂停" in d.status.text())
    busy.clear()
    check_gate.set()
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    assert "<b>text</b>" in d.notes.toPlainText() and calls == ["check", "check"]
    d.action.click()
    wait_for(lambda: d.action.text() == "退出并安装")
    assert calls[-1] == "download"
    busy.set()
    d.action.click()
    assert "install" not in calls and not quit_cb.called
    busy.clear()
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    d.action.click()
    wait_for(lambda: d.action.text() == "退出并安装")
    d.action.click()
    quit_cb.assert_called_once()
    assert calls[-1] == "install"
    parent.close()


if __name__ == "__main__":
    run_ui(Path(sys.argv[1]))
