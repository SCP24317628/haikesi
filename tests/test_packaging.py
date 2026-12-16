import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from haikesi import __version__, windows_version
from haikesi.main import _verify_install
from scripts.check_archive import Failure, archive_version
from scripts.package_release import test_summary as read_results


@pytest.mark.parametrize("release,expected", [
    ("2.9.19", (2, 9, 19, 0)), ("3.0.0-rc.1", (2, 65535, 65535, 1)),
    ("3.0.0", (3, 0, 0, 0)), ("3.0.1-rc.2", (3, 0, 0, 2)),
    ("4.0.0", (4, 0, 0, 0)),
    ("3.1.0-rc.12", (3, 0, 65535, 12)), ("65535.65535.65535", (65535, 65535, 65535, 0)),
])
def test_release_tag_archive_and_windows_version_agree(release, expected):
    assert windows_version(release) == expected
    assert archive_version(f"Haikesi-{release}-win-x64.zip") == (release, ".".join(map(str, expected)))


def test_setup_upgrade_order_and_current_archive():
    ordered = ["2.9.19", "3.0.0-rc.1", "3.0.0-rc.2", "3.0.0-rc.10",
               "3.0.0", "3.0.1-rc.1", "3.0.1", "3.1.0-rc.1", "3.1.0"]
    versions = list(map(windows_version, ordered))
    assert all(left < right for left, right in zip(versions, versions[1:]))
    assert archive_version(f"Haikesi-{__version__}-win-x64.zip")[0] == __version__


@pytest.mark.parametrize("bad", [
    "3.0", "v3.0.0", "03.0.0", "3.65536.0", "3.0.0-rc.0", "3.0.0-rc.01",
    "3.0.0-rc.65536", "3.0.0-rc.1\n", "3.0.0-rc.1+local", "0.0.0-rc.1",
])
def test_invalid_windows_release_is_rejected(bad):
    with pytest.raises(ValueError):
        windows_version(bad)
    with pytest.raises(Failure, match="archive_name"):
        archive_version(f"Haikesi-{bad}-win-x64.zip")


@pytest.fixture
def unpacked(tmp_path):
    root = tmp_path / "中文 解压"
    (root / "_internal").mkdir(parents=True)
    (root / "_internal/resources").mkdir()
    inventory = []
    for name in ("Haikesi.exe", "_internal/python313.dll", "_internal/THIRD_PARTY.md", "_internal/resources/haikesi.ico"):
        data = name.encode()
        (root / name).write_bytes(data)
        inventory.append(hashlib.sha256(data).hexdigest() + "  " + name)
    (root / "_internal/FILES.sha256").write_text("\n".join(inventory), encoding="utf-8")
    return root


def test_local_settings_do_not_change_the_package(unpacked):
    (unpacked / "user_data").mkdir()
    (unpacked / "user_data" / "settings.json").write_bytes(b"{}")
    assert _verify_install(unpacked) == {"verified": 4}


@pytest.mark.parametrize("damage", ["missing", "truncated", "empty", "parent", "duplicate"])
def test_selfcheck_refuses_incomplete_package(unpacked, damage):
    inventory = unpacked / "_internal/FILES.sha256"
    if damage == "missing":
        (unpacked / "_internal/resources/haikesi.ico").unlink()
    elif damage == "truncated":
        (unpacked / "_internal/THIRD_PARTY.md").write_bytes(b"")
    elif damage == "empty":
        inventory.write_bytes(b"")
    elif damage == "parent":
        inventory.write_text("0  ../outside", encoding="utf-8")
    else:
        inventory.write_bytes(inventory.read_bytes() + b"\n0  Haikesi.exe")
    with pytest.raises(ValueError):
        _verify_install(unpacked)


@pytest.mark.parametrize("node", ["failure", "error", "skipped"])
def test_packaging_rejects_unexpected_test_results(tmp_path, node):
    report = tmp_path / "tests.xml"
    report.write_text('<testsuite errors="0" failures="0" skipped="0" tests="1">'
                      f'<testcase name="other"><{node}/></testcase></testsuite>')
    with pytest.raises(ValueError):
        read_results(report)


def test_release_summary_drops_host_metadata_and_counts_subtests(tmp_path):
    report = tmp_path / "tests.xml"
    report.write_text('<testsuite errors="0" failures="0" skipped="0" tests="3" hostname="private-pc">'
                      '<testcase name="example"/></testsuite>')
    [result] = read_results(report)
    assert result["cases"] == 1 and result["subtests"] == 2
    assert "private-pc" not in str(result)


@pytest.mark.skipif(os.name != "nt", reason="Windows command interpreter required")
@pytest.mark.parametrize("case,expected", [
    ("pass", "[PASS]"), ("missing", "缺少程序"), ("offline", "离线自检失败"), ("capture", "窗口采集或推荐显示失败"),
])
def test_batch_results_on_unicode_paths(unpacked, case, expected):
    # Substitute only the child process. Execute the actual batch control flow
    # through cmd.exe so encoding errors in skipped branches are also caught.
    script = Path(__file__).resolve().parents[1] / "packaging" / "自检.cmd"
    lines = []
    for line in script.read_text(encoding="utf-8").splitlines():
        if line.startswith("start "):
            report = "offline" if "offline" in line else "capture"
            line = f'type nul > "%OUT%\\{report}.json"'
            if case == report:
                lines.append(line)
                line = "cmd /d /c exit 1"
        lines.append(line)
    if case == "missing":
        (unpacked / "Haikesi.exe").unlink()
    (unpacked / "自检.cmd").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\r\n")
    result = subprocess.run([os.environ["COMSPEC"], "/d", "/c", "自检.cmd", "--quiet"],
                            env={**os.environ, "TEMP": str(unpacked)}, cwd=unpacked, timeout=5,
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    assert not result.stderr
    assert expected in result.stdout.decode("utf-8")
    assert result.returncode == int(case != "pass")
