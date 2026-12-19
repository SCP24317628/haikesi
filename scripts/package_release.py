"""Create portable/source archives and SHA-256 inventories from allowlisted paths."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haikesi import __version__


def digest(path):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def included(path: Path, base: Path) -> bool:
    relative = path.relative_to(base)
    excluded = {"__pycache__", ".pytest_cache", ".venv", "pytest-of-Admin", "evidence", "user_data"}
    return path.is_file() and not any(part in excluded for part in relative.parts) and path.suffix not in {".pyc", ".pyo", ".tmp"}


def zip_tree(archive: Path, files: list[tuple[Path, str]]):
    if archive.exists():
        raise FileExistsError(f"Archive already exists: {archive}")
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
        for source, relative in sorted(files, key=lambda pair: pair[1]):
            zipped.write(source, relative)


def test_summary(path: Path) -> list[dict]:
    result = []
    for suite in ET.parse(path).getroot().iter("testsuite"):
        counts = {k: int(suite.attrib[k]) for k in ("tests", "errors", "failures", "skipped")}
        cases = suite.findall("testcase")
        skipped = [c for c in cases if c.find("skipped") is not None]
        def allowed_skip(case):
            node = case.find("skipped")
            message = node.get("message", "") if node is not None else ""
            return (
                case.get("classname") == "tests.test_wgc"
                and case.get("name") == "test_actual_wgc_on_own_qt_window"
                and message.startswith("Native WGC ")
            ) or (
                case.get("classname") == "tests.test_full_acceptance_matrix"
                and message.startswith("普通海克斯匹配由客户端确认固定五人队伍")
            )
        if (counts["tests"] <= counts["skipped"] or counts["errors"] or counts["failures"]
                or counts["skipped"] != len(skipped) or counts["tests"] < len(cases) or len(cases) <= len(skipped)
                or suite.find(".//failure") is not None or suite.find(".//error") is not None
                or not all(allowed_skip(c) for c in skipped)):
            raise ValueError("Unexpected test failure, missing result or skip")
        # pytest includes successful subtests in the aggregate count only.
        result.append(dict(counts, cases=len(cases), subtests=counts["tests"] - len(cases),
                           seconds=float(suite.get("time", "0")),
                           skipped_cases=[c.get("name") for c in skipped]))
    if not result:
        raise ValueError("Missing automated test results")
    return result


def package(app: Path, output: Path, verification: Path | None = None):
    app, output = app.resolve(), output.resolve()
    if not (app / "Haikesi.exe").is_file() or app == output:
        raise ValueError("Expected an existing PyInstaller Haikesi directory and a separate archive directory")
    output.mkdir(parents=True, exist_ok=True)
    internal = app / "_internal"
    if not internal.is_dir() or {p.name for p in app.iterdir()} != {"Haikesi.exe", "_internal"}:
        raise ValueError("Expected a clean PyInstaller output folder")
    # Keep attribution with the runtime, but leave developer guides, build logs,
    # verification and test tools outside the end-user download.
    notices = ROOT / "docs" / "licenses"
    shutil.copy2(ROOT / "docs" / "THIRD_PARTY.md", internal / "THIRD_PARTY.md")
    for source in notices.rglob("*"):
        if included(source, notices) and source.name != "METADATA.txt":
            target = internal / "licenses" / source.relative_to(notices)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    verification_files = []
    if verification is not None:
        verification = verification.resolve()
        destination = verification
        selected = ("tests.xml", "source-self-test.json", "exe-self-test.json", "exe-normal-startup.json",
                    "source-ui.png", "exe-ui.png")
        for name in selected:
            source = verification / name
            if not source.is_file():
                raise FileNotFoundError("Missing final verification evidence: " + name)
        reports = {name: json.loads((verification / name).read_text(encoding="utf-8"))
                   for name in selected if name.endswith(".json")}
        if not all(report.get("passed") is True for report in reports.values()) or any(
                reports[name].get("version") != __version__ or reports[name].get("frozen") is not frozen
                for name, frozen in (("source-self-test.json", False), ("exe-self-test.json", True))):
            raise ValueError("All final self-test and ordinary-startup reports must pass")
        summary = {"version": __version__, "gameplay_validation": False,
                   "scope": "Automated tests, offline synthetic OCR, Qt rendering, ordinary EXE startup only",
                   "test_suites": test_summary(verification / "tests.xml"),
                   "reports": {name: {"passed": report["passed"], "sha256": digest(verification / name)}
                               for name, report in reports.items()}}
        summary_path = destination / "SUMMARY.json"
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        verification_files.append(summary_path)
    inventory = {file.relative_to(app).as_posix(): digest(file) for file in sorted(app.rglob("*"))
                 if included(file, app) and file.name != "FILES.sha256"}
    (internal / "FILES.sha256").write_text("".join(f"{sha}  {name}\n" for name, sha in inventory.items()), encoding="utf-8")
    base = f"Haikesi-{__version__}-win-x64"
    portable = output / (base + ".zip")
    zip_tree(portable, [(file, base + "/" + file.relative_to(app).as_posix()) for file in app.rglob("*") if included(file, app)])
    source_files = []
    scripts = {"build.ps1", "collect_licenses.py", "fetch_snapshot.py", "import_aramhex.py", "package_release.py",
               "update_spell_names.py", "check_catalog_ocr.py",
               "shop_audit.py", "check_packaged_startup.py", "check_release_update.py",
               "check_archive.py", "check_portable_matrix.py", "check_single_exe.py", "make_installer.ps1"}
    for folder in ("haikesi", "resources", "scripts", "tests", "packaging", "docs"):
        for path in (ROOT / folder).rglob("*"):
            if folder == "scripts" and path.name not in scripts:
                continue
            if included(path, ROOT):
                source_files.append((path, "haikesi-source/" + path.relative_to(ROOT).as_posix()))
    for path in ROOT.iterdir():
        if path.is_file() and (path.suffix == ".md" or path.name in {"launcher.py", "requirements.lock"}):
            source_files.append((path, "haikesi-source/" + path.name))
    source_files.extend((path, "haikesi-source/verification/" + path.name) for path in verification_files)
    source = output / (f"Haikesi-{__version__}-source.zip")
    zip_tree(source, source_files)
    report = {"version": __version__, "portable_files": len(inventory) + 1,
              "source_files": len(source_files), "archives": [{"file": file.name, "bytes": file.stat().st_size,
              "sha256": digest(file)} for file in (portable, source)]}
    (output / "DELIVERY.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "SHA256SUMS.txt").write_text("".join(f"{row['sha256']}  {row['file']}\n" for row in report["archives"]), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--verification", type=Path)
    options = parser.parse_args()
    print(json.dumps(package(options.app, options.output, options.verification), ensure_ascii=False, indent=2))
