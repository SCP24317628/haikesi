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


def test_player_facing_docs_and_installer_do_not_show_shortcuts():
    root = Path(__file__).resolve().parents[1]
    for path in ("README.md", "INTEGRATION.md", "docs/PRD.md", "docs/TEST_REPORT.md",
                 "packaging/使用说明.txt", "packaging/Haikesi.iss"):
        text = (root / path).read_text(encoding="utf-8-sig")
        for term in ("F6", "F7", "F8", "队聊", "补发", "简报", "全队可见", "/team"):
            assert term not in text, (path, term)


def test_legacy_release_notes_keep_unrelated_changes():
    notes = ("## 选人和对局\r\n\r\n"
             "- **F6 发己方队聊简报**。每人一行。\r\n"
             "- **按住 Tab 看本局速览**。松手收起。已移除 F7 快捷键。\r\n"
             "- 按 P 看装备。\r\n\r\n"
             "## F8\r\n两行内容\r\n### 细节\r\n示例\r\n"
             "## 验收范围\r\n选人测试通过。F6 在模拟队聊中验证。局内消息以游戏实际显示为准。\r\n"
             "预览已适配高分屏。")
    assert ui._public_notes(notes) == (
        "## 选人和对局\n\n- **按住 Tab 看本局速览**。松手收起。\n- 按 P 看装备。\n\n"
        "## 验收范围\n选人测试通过。\n预览已适配高分屏。")
    assert not ui._public_notes("按 f8 使用\n按F7查看\n战绩简报")
    assert ui._public_notes("改进 UTF8 支持") == "改进 UTF8 支持"


def metadata():
    return {"draft": False, "prerelease": False, "tag_name": "v99.12.1",
            "html_url": up.HOME + "/tag/v99.12.1",
            "assets": [{"name": up.SETUP, "state": "uploaded", "size": RELEASE.size,
                        "digest": "sha256:" + RELEASE.sha256, "browser_download_url": RELEASE.url}]}


@pytest.mark.parametrize("bad", ["0.01.1", "1.2", "v2.3.4", "1.2.3-rc", "01.2.3", "65536.2.3", None, True])
def test_version_is_strict(bad):
    with pytest.raises(up.UpdateError):
        up.version(bad)


@pytest.mark.parametrize("local,remote,newer", [
    ("2.9.19", "3.0.0", True),
    ("3.0.0-rc.1", "2.9.19", False),
    ("3.0.0-rc.1", "3.0.0", True),
    ("3.0.0-rc.10", "3.0.0", True),
    ("3.0.0", "3.0.0", False),
    ("3.0.0", "3.0.1", True),
    ("3.0.1-rc.1", "3.0.0", False),
    ("3.0.1-rc.1", "3.0.1", True),
    ("3.0.0", "4.0.0", True),
    ("3.0.1-rc.5", "4.0.0", True),
    ("4.0.0", "4.0.0", False),
    ("4.0.0", "3.0.0", False),
])
def test_stable_update_order_including_local_candidates(monkeypatch, local, remote, newer):
    monkeypatch.setattr(up, "__version__", local)
    assert replace(RELEASE, number=remote).newer is newer


def test_candidate_tag_cannot_masquerade_as_a_stable_update(monkeypatch):
    monkeypatch.setattr(up, "__version__", "3.0.0-rc.1")
    tag = "v3.0.0-rc.2"
    body = metadata()
    body.update(tag_name=tag, html_url=f"{up.HOME}/tag/{tag}")
    body["assets"][0]["browser_download_url"] = f"{up.HOME}/download/{tag}/{up.SETUP}"
    with pytest.raises(up.UpdateError, match="版本号"):
        up.parse_release(body)
    with pytest.raises(up.UpdateError, match="版本号"):
        _ = replace(RELEASE, number=tag[1:]).newer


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
    monkeypatch.setattr(up, "update_root", lambda *, download_only=False: root)
    monkeypatch.setattr(up, "safe_label", lambda path: True)
    monkeypatch.setattr(up, "_stream", lambda url: [CONTENT[:4], CONTENT[4:]])
    return root


def test_active_slow_download_is_not_aborted_at_five_minutes(fixture_root, monkeypatch):
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(up, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(up, "_pe_versions", lambda _: [up.version(RELEASE.number) + (0,)] * 2)

    def slow(_):
        yield CONTENT[:4]
        clock.now += 301
        yield CONTENT[4:]

    monkeypatch.setattr(up, "_stream", slow)
    result = up.download(RELEASE, threading.Event(), Mock())
    assert result.read_bytes() == CONTENT and clock.now > 300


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


@pytest.mark.parametrize("local", ["2.9.19", "3.0.0-rc.1"])
def test_install_stable_after_rc_or_legacy_and_reject_repeat(fixture_root, monkeypatch, local):
    import psutil
    release = replace(RELEASE, number="3.0.0")
    monkeypatch.setattr(up, "__version__", local)
    monkeypatch.setattr(up, "_game_running", lambda: False)
    monkeypatch.setattr(psutil, "pid_exists", lambda _: False)
    monkeypatch.setattr(up, "check_latest", lambda: release)
    monkeypatch.setattr(up, "_pe_versions", lambda _: [(3, 0, 0, 0)] * 2)
    opened = Mock()
    monkeypatch.setattr(os, "startfile", opened, raising=False)
    path = up.download(release, threading.Event(), Mock())
    request = json.dumps([os.getppid(), path.parent.name, release.number, release.sha256])
    up._install(request)
    opened.assert_called_once_with(str(path), "open", cwd=str(path.parent))
    monkeypatch.setattr(up, "__version__", "3.0.0")
    with pytest.raises(up.UpdateError, match="更新请求无效"):
        up._install(request)
    assert opened.call_count == 1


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


@pytest.mark.parametrize("level", [None, 0, 0x1000, 0x3000, 0x3001, 0x4000, 0x5000])
def test_permissions_fail_closed(monkeypatch, level):
    monkeypatch.setattr(up, "integrity", lambda: level)
    lookup = Mock(side_effect=AssertionError("Rejected callers must not access a user directory"))
    monkeypatch.setattr(up.ctypes, "WinDLL", lookup, raising=False)
    with pytest.raises(up.UpdateError):
        up.update_root()
    if level != 0x3000:
        with pytest.raises(up.UpdateError):
            up.update_root(download_only=True)
    lookup.assert_not_called()


@pytest.fixture
def isolated_update_directory(tmp_path, monkeypatch):
    """Exercise the actual permission gate with a synthetic LocalAppData and no shell access."""
    def locate(_hwnd, csidl, _token, _flags, buf):
        assert csidl == 28
        buf.value = str(tmp_path)
        return 0

    libraries = {"shell32": SimpleNamespace(SHGetFolderPathW=locate),
                 "kernel32": SimpleNamespace(GetDriveTypeW=lambda _: 3)}
    monkeypatch.setattr(up, "ctypes", SimpleNamespace(create_unicode_buffer=up.ctypes.create_unicode_buffer,
                                                       WinDLL=libraries.__getitem__))
    monkeypatch.setattr(up, "safe_label", lambda path: path.is_relative_to(tmp_path))
    monkeypatch.setattr(up, "_stream", lambda url: [CONTENT])
    forbidden = Mock(side_effect=AssertionError("No helper or installer may start"))
    monkeypatch.setattr(up.subprocess, "Popen", forbidden)
    monkeypatch.setattr(up.os, "startfile", forbidden, raising=False)
    return tmp_path / "HaikesiPure" / "updates"


@pytest.mark.parametrize("level", [0x2000, 0x2100, 0x3000])
def test_download_permission_is_distinct_from_install(isolated_update_directory, monkeypatch, level):
    monkeypatch.setattr(up, "integrity", lambda: level)
    assert up.update_root(download_only=True) == isolated_update_directory
    if level == 0x3000:
        with pytest.raises(up.UpdateError):
            up.update_root()
    else:
        assert up.update_root() == isolated_update_directory


def test_elevated_download_still_rejects_unsafe_directory(isolated_update_directory, monkeypatch):
    monkeypatch.setattr(up, "integrity", lambda: 0x3000)
    monkeypatch.setattr(up, "safe_label", lambda path: path != isolated_update_directory)
    stream = Mock(side_effect=AssertionError("Unsafe directory must abort before downloading"))
    monkeypatch.setattr(up, "_stream", stream)
    with pytest.raises(up.UpdateError):
        up.download(RELEASE, threading.Event(), Mock())
    stream.assert_not_called()
    assert not list(isolated_update_directory.glob("setup-*"))


def test_elevated_download_verifies_and_discards_without_launch(isolated_update_directory, monkeypatch):
    import psutil

    monkeypatch.setattr(up, "integrity", lambda: 0x3000)
    monkeypatch.setattr(up, "sys", SimpleNamespace(frozen=True, executable="test-only.exe"))
    monkeypatch.setattr(psutil, "pid_exists", Mock(side_effect=AssertionError("No parent-process lookup")))
    gate = Mock(wraps=up.update_root)
    monkeypatch.setattr(up, "update_root", gate)
    pe = Mock(return_value=[up.version(RELEASE.number) + (0,)] * 2)
    monkeypatch.setattr(up, "_pe_versions", pe)
    path = up.download(RELEASE, threading.Event(), Mock())
    gate.assert_called_once_with(download_only=True)
    assert path.parent.parent == isolated_update_directory and up.FOLDER.fullmatch(path.parent.name)
    assert path.name == up.SETUP and path.read_bytes() == CONTENT
    pe.assert_called_once_with(path.parent / "download.part")
    assert b"ZoneId=3" in Path(str(path) + ":Zone.Identifier").read_bytes()
    assert up.manual_install_folder(path, RELEASE) == path.parent
    pe.assert_called_with(path)

    request = json.dumps([os.getppid(), path.parent.name, RELEASE.number, RELEASE.sha256])
    with pytest.raises(up.UpdateError):
        up.schedule_install(path, RELEASE)
    with pytest.raises(up.UpdateError):
        up._install(request)
    up.subprocess.Popen.assert_not_called()
    up.os.startfile.assert_not_called()
    assert path.read_bytes() == CONTENT

    path.write_bytes(b"x" * len(CONTENT))
    with pytest.raises(up.UpdateError, match="SHA-256"):
        up.manual_install_folder(path, RELEASE)
    gate.reset_mock()
    up.discard_download(path)
    gate.assert_called_once_with(download_only=True)
    assert not path.parent.exists()
    with pytest.raises(up.UpdateError, match="SHA-256"):
        up.download(replace(RELEASE, sha256="0" * 64), threading.Event(), Mock())
    assert not list(isolated_update_directory.iterdir())
    up.subprocess.Popen.assert_not_called()
    up.os.startfile.assert_not_called()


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


def test_player_report_separates_checks_from_system_details(tmp_path):
    report = ui.environment_report(tmp_path)
    report.update(game_path_configured=True, game_path_valid=False,
                  local_data_available=False, models_present=False,
                  state_directory_writable=False, install_label_ok=True, update_integrity_ok=True,
                  capture={"code": "TARGET_BACKGROUND", "target_integrity": "高"})
    view = ui.describe(report)
    for advice in ("切回游戏", "重新选择 Game 文件夹", "重新安装助手", "更新数据", "无法保存设置和收藏"):
        assert advice in view
    assert not any(word in view for word in ("Windows", "临时", "权限", "内部版本", "GB", "程序更新"))
    assert all(key in report for key in ("windows_build", "temp_free_gib", "process_integrity"))


def test_local_log_uses_enumerated_events_only(tmp_path):
    up.append_log(tmp_path, "check")
    up.append_log(tmp_path, "https://example.invalid/private")
    up.append_log(tmp_path, "download", "0.0.0\nprivate")
    up.append_log(tmp_path, "cancel")
    assert len(up.read_update_log(tmp_path)) == 2
    assert "private" not in (tmp_path / "update.log").read_text(encoding="utf-8")


def test_log_preserves_candidate_and_stable_entries(tmp_path):
    up.append_log(tmp_path, "check", "3.0.0-rc.1")
    up.append_log(tmp_path, "found", "3.0.0")
    up.append_log(tmp_path, "found", "3.0.0-rc.1\nprivate")
    up.append_log(tmp_path, "found", "3.0.0-rc.0")
    entries = up.read_update_log(tmp_path)
    assert [line.split("  ")[1] for line in entries] == ["v3.0.0-rc.1", "v3.0.0"]
    assert "private" not in (tmp_path / "update.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("task,error,expected", [
    ("environment", OSError("secret"), "检测"),
    ("feedback", OSError("secret"), "保存问题报告"),
    ("check", up.UpdateError("GitHub 未提供有效的 SHA-256，已停止更新。"), "稍后再试"),
    ("download", up.UpdateError("请用普通用户权限重启助手后更新，无需管理员权限。"), "发布页"),
    ("download", up.UpdateError("SHA-256 校验失败，请重新下载。"), "重新下载"),
    ("install", OSError("secret"), "重新检查更新"),
])
def test_player_errors(task, error, expected):
    text = ui._failure(task, error)
    assert expected in text
    assert not any(word in text for word in ("secret", "SHA-256", "GitHub", "完整性"))


def test_offscreen_update_ui(tmp_path):
    proc = subprocess.run([sys.executable, "-B", "-m", "tests.test_maintenance", str(tmp_path)],
                          env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
                          cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")


def run_ui(directory):
    from PySide6.QtWidgets import QApplication, QLabel, QWidget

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
        return replace(RELEASE, notes=RELEASE.notes + "\n旧版 F6 队聊简报\nF7\nF8")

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
        settings = {} if offline else {"hotkey": "F11"}
        d = ui.MaintenanceDialog(parent, None, directory, settings, busy.is_set, quit_cb, offline)
        d.resize(740, 500)
        d.show()
        app.processEvents()
        assert d.tabs.tabText(d.tabs.currentIndex()) == "快速上手"
        assert not d._task and not d.output.toPlainText() and d.details.isHidden()
        visible = " ".join(w.text() for w in d.findChildren(QLabel) if w.isVisible())
        assert all(key in visible for key in ("选英雄", "挑强化", "买装备",
                                             "胜率仅自己可见", "本局速览", "按住", "松开即收起"))
        shortcuts = d.tabs.currentWidget().findChildren(QLabel, "guideKey")
        assert {label.text() for label in shortcuts} == {"Tab", "P"}
        guide = " ".join(w.text() for w in d.tabs.findChildren(QLabel))
        assert not any(word in guide for word in ("Ctrl", "F6", "F7", "F8", "F11", "候选标题小图",
                                                  "队聊", "简报", "全队可见", "补发"))
        assert all(label.isVisible() and label.width() >= label.sizeHint().width() for label in shortcuts)
        assert not any(i.geometry().intersects(j.geometry()) for i in shortcuts for j in shortcuts if i is not j)
        assert not any(word in visible for word in ("Windows", "SHA-256", "GitHub", "权限", "目录", "日志"))
        return d

    up.integrity = Mock(return_value=0x3000)
    offline = dialog(True)
    up.integrity.assert_not_called()
    assert not offline.action.isEnabled()
    offline.check_update()
    offline.tabs.setCurrentIndex(1)
    answers = " ".join(w.text() for w in offline.findChildren(QLabel) if w.isVisible())
    assert all(key in answers for key in ("没认出英雄？", "主窗口「本局强化」", "记为已选", "按住 Tab"))
    offline.tabs.setCurrentIndex(2)
    highlights = " ".join(w.text() for w in offline.findChildren(QLabel) if w.isVisible())
    assert all(key in highlights for key in ("本局速览", "英雄优选", "下轮品质概率", "强化联动", "五杀摇滚", "技能候选卡",
                                             "持有胜率", "命运之武器", "确认拿到", "短暂显示", "按 P"))
    assert not any(word in answers + highlights for word in ("最近候选", "打开攻略", "本局攻略",
                                                            "都只发一条", "精简版"))
    offline.tabs.setCurrentIndex(3)
    offline.environment.click()
    wait_for(lambda: not offline._task)
    assert "游戏目录" in offline.output.toPlainText() and "手动运行安装包" in offline.output.toPlainText()
    assert all(word not in offline.output.toPlainText() for word in ("Windows", "权限", "临时", "内部版本"))
    assert "暂停" not in offline.status.text()
    offline.history.click()
    assert offline.log.isVisible() and "暂无" in offline.log.toPlainText()
    offline.feedback.click()
    wait_for(lambda: not offline._task)
    assert list((directory / "feedback").glob("*.zip"))
    assert offline.folder.isVisible() and str(directory) not in offline.status.text()
    offline.close()
    up.integrity.return_value = 0x2000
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
    assert calls == ["check", "check"] and d.details.isVisible()
    assert RELEASE.number in d.status.text() and RELEASE.notes not in d.status.text()
    assert RELEASE.sha256 not in d.status.text()
    d.details.click()
    details = app.activeModalWidget()
    note = details.findChild(ui.QTextBrowser).toPlainText()
    assert RELEASE.notes in note and RELEASE.number in note
    assert not any(word in note for word in ("F6", "F7", "F8", "队聊", "简报"))
    assert RELEASE.sha256 not in note and "SHA-256" not in note
    assert d._release.sha256 == RELEASE.sha256
    details.reject()
    d.action.click()
    wait_for(lambda: d.action.text() == "退出并安装")
    assert calls[-1] == "download"
    busy.set()
    d.action.click()
    assert "install" not in calls and not quit_cb.called
    busy.clear()
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    d.cancel.click()
    assert d.details.isHidden() and not d._release and "取消" in d.status.text()
    # GitHub's latest endpoint only returns stable tags, including when running an RC.
    current = "2.9.19" if "-rc." in ui.__version__ else ui.__version__
    up.check_latest = Mock(return_value=replace(RELEASE, number=current))
    d.action.click()
    wait_for(lambda: not d._task)
    assert "无需更新" in d.status.text() and d.details.isHidden()
    up.check_latest = check
    ui.QDesktopServices = Mock()
    up.download = Mock(side_effect=up.UpdateError("请用普通用户权限重启助手后更新，无需管理员权限。"))
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    d.action.click()
    wait_for(lambda: not d._task)
    assert "发布页" in d.status.text() and d.action.isEnabled() and not quit_cb.called
    assert d.action.text() == "浏览器下载" and not ui.QDesktopServices.openUrl.called
    d.cancel.click()
    assert not d._browser and not d._release
    for error in ("更新目录权限异常，请在普通用户目录重新安装。", "下载超时。", "SHA-256 校验失败。"):
        ui.QDesktopServices.openUrl.reset_mock()
        up.download = Mock(side_effect=up.UpdateError(error))
        d.action.click()
        wait_for(lambda: d.action.text() == "确认下载")
        d.action.click()
        wait_for(lambda: not d._task)
        assert not ui.QDesktopServices.openUrl.called and not quit_cb.called
        if "校验" in error:
            assert not d._browser and "重新下载" in d.status.text()
        else:
            assert d._browser and d.action.text() == "浏览器下载"
            ui.QDesktopServices.openUrl.return_value = False
            d.action.click()
            assert RELEASE.download_url in d.status.text() and not quit_cb.called
            ui.QDesktopServices.openUrl.return_value = True
            d.action.click()
            url, = ui.QDesktopServices.openUrl.call_args.args
            assert url.toString() == RELEASE.download_url and not d._browser and not quit_cb.called
        assert d.action.text() == "检查新版"
    up.download = download
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    d.action.click()
    wait_for(lambda: d.action.text() == "退出并安装")
    d.action.click()
    quit_cb.assert_called_once()
    assert calls[-1] == "install"

    # A high-integrity Explorer starts the assistant elevated even on a double-click.
    quit_cb.reset_mock()
    up.integrity.return_value = 0x3000
    up.schedule_install = Mock(side_effect=AssertionError("must not run an elevated installer"))
    file = directory / "setup-abc12345" / up.SETUP
    up.discard_download = Mock()
    up.manual_install_folder = Mock(return_value=file.parent)
    ui.QDesktopServices = Mock()

    def found():
        elevated = dialog(False)
        elevated.action.click()
        wait_for(lambda: elevated.action.text() == "确认下载")
        assert "手动运行安装包" in elevated.status.text()
        return elevated

    def verified():
        elevated = found()
        up.download = Mock(return_value=file)
        elevated.action.click()
        wait_for(lambda: elevated.action.text() == "退出并打开文件夹")
        assert up.download.call_count == 1 and not quit_cb.called
        assert "已验证" in elevated.status.text() and up.SETUP in elevated.status.text()
        assert elevated._installer == file and not elevated._pending_download
        assert elevated.action.width() >= elevated.action.sizeHint().width()
        assert not elevated.action.geometry().intersects(elevated.cancel.geometry())
        return elevated

    d = verified()
    busy.set()
    d.action.click()
    busy.clear()
    up.discard_download.assert_called_once_with(file)
    assert not up.manual_install_folder.called and not ui.QDesktopServices.openUrl.called
    assert not quit_cb.called and "暂停" in d.status.text()
    d.close()

    # Cancellation wins on either side of the worker -> Qt result handoff.
    for late in (False, True):
        up.discard_download.reset_mock()
        d = found()
        release_worker = threading.Event()
        started = threading.Event()

        def stop_near_rename(*args):
            started.set()
            assert release_worker.wait(3)
            return file

        up.download = stop_near_rename
        d.action.click()
        d._timer.stop()
        assert started.wait(3)
        if not late:
            release_worker.set()
            wait_for(lambda: d._pending_download == file)
        d.close()
        release_worker.set()
        wait_for(lambda: up.discard_download.called)
        up.discard_download.assert_called_once_with(file)
        assert not d._installer and not d._pending_download and not quit_cb.called

    up.discard_download.reset_mock()
    d = verified()
    up.manual_install_folder.side_effect = up.UpdateError("SHA-256 校验失败，请重新下载。")
    d.action.click()
    wait_for(lambda: not d._task)
    assert not quit_cb.called and not ui.QDesktopServices.openUrl.called
    up.discard_download.assert_called_once_with(file)
    up.manual_install_folder.side_effect = None
    d.close()

    for success in (False, True):
        up.discard_download.reset_mock()
        ui.QDesktopServices.openUrl.reset_mock()
        ui.QDesktopServices.openUrl.return_value = success
        d = verified()
        assert not ui.QDesktopServices.openUrl.called
        d.action.click()
        wait_for(lambda: not d._task)
        url, = ui.QDesktopServices.openUrl.call_args.args
        assert url.isLocalFile() and Path(url.toLocalFile()) == file.parent
        assert not up.schedule_install.called and not d._installer
        if success:
            quit_cb.assert_called_once()
            assert not d.isVisible()
        else:
            assert not quit_cb.called and d.isVisible()
            assert "%LOCALAPPDATA%" in d.status.text() and file.parent.name in d.status.text()
            assert str(directory) not in d.status.text()
        d.close()
        assert not up.discard_download.called
    # Installed users can update directly from the in-app maintenance dialog.
    quit_cb.reset_mock()
    parent.options = {"auto_program_update": True}
    program = Mock(active=False, staged=False, pending=None)
    def stage(number, *, pending=None, **_):
        program.staged = True
        program.pending = pending
    program.stage.side_effect = stage
    program.install_pending.side_effect = lambda: True
    parent.controller.program_update = program
    d = dialog(False)
    up.check_latest = Mock(return_value=RELEASE)
    up.download = Mock(return_value=file)
    d.action.click()
    wait_for(lambda: d.action.text() == "确认下载")
    assert "直接更新" in d.status.text()
    d.action.click()
    wait_for(lambda: not d._task)
    assert d.action.text() == "立即更新"
    parent.controller.program_update.stage.assert_called_once()
    d.action.click()
    wait_for(lambda: quit_cb.called)
    program.install_pending.assert_called_once()
    d.close()
    up.discard_download.assert_not_called()
    parent.close()


if __name__ == "__main__":
    run_ui(Path(sys.argv[1]))
