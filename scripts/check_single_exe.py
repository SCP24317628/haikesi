"""Verify the public one-file download in isolation, without opening a game."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haikesi import __version__, windows_version
from scripts.check_archive import inspect_pe, RUNTIME, WINDOWS_DLLS, PRIVATE
from scripts.check_packaged_startup import verify as check_startup
from scripts.check_portable_matrix import launch, require, sha256


def check_embedded(exe, report):
    imports, binaries = set(), set()
    version = inspect_pe(exe.read_bytes(), True, imports)
    require(version == ".".join(map(str, windows_version(__version__))), "wrong_file_version")
    archive = CArchiveReader(str(exe))
    names = {key.replace("\\", "/").casefold(): key for key in archive.toc}
    require(len(names) == len(archive.toc), "duplicate_path")
    required = {path.removeprefix("_internal/") for path in RUNTIME}
    required.update({"third_party.md", "licenses/aramhex/license.txt", "licenses/python/license.txt",
                     "licenses/inventory.json", "resources/haikesi.ico"})
    require(required.issubset(names), "missing_embedded_file")
    for name, key in names.items():
        require(PRIVATE.isdisjoint(name.split("/")) and not name.startswith(
            ("tests/", "docs/", "scripts/", "verification/", "packaging/"))
            and not name.endswith((".cmd", ".ps1", ".bat", ".lnk", ".log")), "unexpected_payload")
        if name.endswith((".dll", ".pyd", ".exe")):
            binaries.add(name.rsplit("/", 1)[-1])
            inspect_pe(archive.extract(key), False, imports)
    missing = {name for name in imports - binaries - WINDOWS_DLLS
               if not name.startswith(("api-ms-win-", "ext-ms-win-"))}
    require(not missing, "missing_dependency")
    report.update(file_version=version, binaries=len(binaries), imports=len(imports),
                  embedded_entries=len(names), unresolved_imports=len(missing))


def verify(exe, output):
    require(exe.name == "Haikesi.exe" and output.suffix.lower() == ".json", "invalid_path")
    report = dict(version=__version__, scope="single_file_windows", sha256=sha256(exe),
                  bytes=exe.stat().st_size, gameplay_validation=False, separate_machine=False,
                  cases=[], passed=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        check_embedded(exe, report)
        with tempfile.TemporaryDirectory(prefix="one-", dir=ROOT) as folder:
            work = Path(folder)
            app = work / "桌面 单文件"
            app.mkdir()
            candidate = app / exe.name
            shutil.copyfile(exe, candidate)
            for scale in (100, 125, 150, 200):
                launch(app, work, report, f"offline-{scale}", scale)
                require(not list(work.rglob("_MEI*")), "temporary_runtime_left")
            startup = check_startup(candidate, work / "startup.json")
            report["startup"] = startup
            require(startup["passed"] and startup["onefile"] and startup["mei_cleanup"],
                    "normal_onefile_launch_failed")
            require(list(app.iterdir()) == [candidate] and sha256(candidate) == report["sha256"],
                    "files_beside_executable")
        report.update(passed=True, standalone=True, temporary_cleanup=True)
    finally:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    result = verify(options.exe.resolve(), options.output.resolve())
    print(json.dumps(result, ensure_ascii=True))
