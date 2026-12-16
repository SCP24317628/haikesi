"""Offline Windows release check for a trusted, locally built Haikesi portable ZIP.

Run with the development Python. Only the temporary extracted EXE runs, always
with --self-test and the offscreen Qt plugin. No existing installation is used.
The isolated profiles and Qt scales simulate portability on this host. They
cannot establish compatibility with another Windows installation or a live game.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import zipfile

from PIL import Image


class CheckFailed(Exception):
    """Only fixed, path-free diagnostic identifiers may be written to the report."""


def require(condition, code):
    if not condition:
        raise CheckFailed(code)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def extract(archive, destination):
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        require(members, "empty_archive")
        base = members[0].filename.split("/")[0]
        version = re.fullmatch(r"Haikesi-([0-9][0-9a-zA-Z.-]*)-win-x64", base)
        require(version, "invalid_portable_root")
        names = set()
        longest = 0
        for member in members:
            parts = member.filename.split("/")
            require(len(parts) > 1 and parts[0] == base and all(
                part not in ("", ".", "..") and not os.path.isreserved(part)
                and "\\" not in part and ":" not in part for part in parts
            ), "unsafe_member")
            require(not stat.S_ISLNK(member.external_attr >> 16), "linked_member")
            key = member.filename.casefold()
            require(key not in names, "duplicate_member")
            names.add(key)
            longest = max(longest, len(str(destination / member.filename).encode("utf-16-le")) // 2)
        require(longest < 260, "extraction_path_too_long")
        package.extractall(destination)  # ZipFile verifies CRC while extracting each member.
    return destination / base, version[1], longest


def verify_inventory(root):
    inventory = root / "_internal" / "FILES.sha256"
    require({p.name for p in root.iterdir()} == {"Haikesi.exe", "_internal"}, "unexpected_top_level")
    files = {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file() and p != inventory}
    count = len(files)
    require("Haikesi.exe" in files and not (root / "user_data").exists(), "invalid_portable_tree")
    for line in inventory.read_text(encoding="utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        require(separator and name in files, "invalid_manifest_member")
        require(sha256(files.pop(name)) == digest.lower(), "manifest_hash_mismatch")
    require(not files, "unexpected_files")
    return count


def isolated_environment(profile, scale):
    windows = Path(os.environ["SystemRoot"])
    local, roaming, temp = profile / "Local", profile / "Roaming", profile / "Temp"
    for path in (local, roaming, temp):
        path.mkdir(parents=True, exist_ok=True)
    # Use an allowlist, so no Python/Qt overrides, proxies, keys, DLL paths
    # or existing profile settings are inherited from the developer shell.
    return {
        "SystemRoot": str(windows), "WINDIR": str(windows), "SystemDrive": windows.drive,
        "PATH": os.pathsep.join(map(str, (windows / "System32", windows))),
        "USERPROFILE": str(profile), "HOME": str(profile), "APPDATA": str(roaming),
        "LOCALAPPDATA": str(local), "TEMP": str(temp), "TMP": str(temp),
        "QT_QPA_PLATFORM": "offscreen", "QT_SCALE_FACTOR": str(scale / 100),
    }


def launch(root, work, report, case, scale, expected_error=None):
    row = {"case": case, "scale_percent": scale, "passed": False}
    report["cases"].append(row)
    output = work / (case + ".json")
    image = work / (case + ".png")
    env = isolated_environment(work / f"profile-{scale}", scale)
    started = time.monotonic()
    result = subprocess.run([str(root / "Haikesi.exe"), "--offline", "--self-test", str(output),
                             "--smoke-test", str(image)], env=env, cwd=work, timeout=90,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    row.update(exit_code=result.returncode, elapsed_seconds=round(time.monotonic() - started, 3))
    require(output.is_file(), "missing_self_test_report")
    diagnostic = json.loads(output.read_text(encoding="utf-8"))
    require(diagnostic.get("version") == report["version"] and diagnostic.get("frozen") is True,
            "wrong_executable")
    require(diagnostic.get("offline") is True and diagnostic.get("network_attempts") == [],
            "offline_check_failed")
    row["network_attempts"] = 0
    if expected_error:
        require(result.returncode != 0 and diagnostic.get("passed") is False, "damage_not_rejected")
        require(any(e.get("type") == "ValueError" and expected_error in e.get("message", "")
                    for e in diagnostic.get("errors", [])), "unspecific_damage_error")
        row.update(expected_error=expected_error, passed=True)
        return
    require(result.returncode == 0 and diagnostic.get("passed") is True and not diagnostic.get("errors"),
            "self_test_failed")
    checks = diagnostic["checks"]
    require(checks["qt"]["rendered"] and checks["qt"]["chinese_glyph_available"], "qt_check_failed")
    require(checks["ocr"]["recognized"] == "珠光莲花" and checks["ocr"]["models"] == 3, "ocr_check_failed")
    guide = checks["guide"]
    require(guide["rendered"] and guide["key"] == "Tab" and guide["top"] == 3
            and guide["odds"] == [26.1, 41.9, 32.0] and guide["pairs"] == 3, "tab_guide_failed")
    require(all(checks[key]["lines"] == 5 and not checks[key]["sent"]
                for key in ("draft_report", "match_report"))
            and checks["match_report"]["key"] == "F6" and checks["chat_keys"]["scan_codes"]
            and checks["match_report"]["champion_names"]
            and checks["coach"] == {"synthetic": True, "lines": 1, "sent": False}
            and not checks["chat_keys"]["sent"], "report_preview_failed")
    require(checks.get("aramhex") == {"patch": "16.24", "seq": 27, "hero_augments": 24596,
                                      "destiny_items": 303, "pentakill": 687, "pages": 3},
            "aramhex_check_failed")
    require(checks["shop"]["readback"] and checks["shop"]["cleaned"], "temporary_shop_check_failed")
    require(checks["snapshot"]["heroes"] == checks["snapshot"]["hero_details"] > 0, "snapshot_check_failed")
    with Image.open(image) as screenshot:
        require(screenshot.format == "PNG" and screenshot.size == (checks["qt"]["width"], checks["qt"]["height"]),
                "invalid_render")
        row["render_pixels"] = list(screenshot.size)
        screenshot.verify()
    with Image.open(image) as screenshot:
        low, high = screenshot.convert("L").getextrema()
        require(high - low > 50, "blank_render")
    baseline = report["cases"][0]["render_pixels"]
    require(all(abs(size - initial * scale / 100) <= 1 for size, initial in zip(row["render_pixels"], baseline)),
            "incorrect_qt_scale")
    row.update(heroes=checks["snapshot"]["heroes"], models=checks["ocr"]["models"], passed=True)


def verify(archive, report):
    require(os.name == "nt", "windows_required")
    report.update(archive_sha256=sha256(archive), isolated_profiles=True, offscreen=True)
    # A short project-local directory avoids the real profile, even for temp files.
    with tempfile.TemporaryDirectory(prefix="hks-", dir=Path(__file__).resolve().parents[1]) as temporary:
        work = Path(temporary)
        root, version, length = extract(archive, work / "纯净版 解压测试")
        report.update(version=version, longest_extracted_path_utf16=length, files_verified=verify_inventory(root))
        manifest_digest = sha256(root / "_internal" / "FILES.sha256")
        for scale in (100, 125, 150, 200):
            for run in (1, 2):
                launch(root, work, report, f"launch-{scale}-{run}", scale)
        for case, relative, message in (
            ("damaged-model", "models/PP-OCRv6_rec_small.onnx", "OCR 模型哈希不匹配"),
            ("damaged-data", "tencent/hero_51.json", "腾讯资源哈希不匹配"),
        ):
            target = root / "_internal" / "resources" / relative
            original = target.read_bytes()
            try:
                target.write_bytes(original + b"\n")
                launch(root, work, report, case, 100, message + "：" + target.name)
            finally:
                target.write_bytes(original)
        launch(root, work, report, "restored", 100)
        require(sha256(root / "_internal" / "FILES.sha256") == manifest_digest and verify_inventory(root) == report["files_verified"],
                "installed_files_changed")
        report["restored_inventory_verified"] = True
    require(not work.exists(), "temporary_cleanup_failed")
    report.update(temporary_cleanup=True, passed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = {"scope": "same_host_isolated_portable_zip", "gameplay_validation": False,
              "separate_windows_installation": False, "passed": False, "cases": []}
    try:
        require(args.output.suffix.lower() == ".json" and args.archive.resolve() != args.output.resolve(),
                "invalid_report_destination")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        verify(args.archive, report)
    except Exception as error:
        report["error"] = str(error) if isinstance(error, CheckFailed) else type(error).__name__
    if report.get("error") != "invalid_report_destination":
        try:
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            print("Cannot write portable check report")
            return 1
    print(json.dumps({"passed": report["passed"], "cases": len(report["cases"]),
                      "error": report.get("error")}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
