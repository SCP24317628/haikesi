"""Check a locally built Windows portable ZIP without extracting or executing it."""
from __future__ import annotations

import argparse
import hashlib
import json
import ntpath
from pathlib import Path
import re
import stat
import sys
import zipfile

import pefile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haikesi import windows_version


# Do not let a developer's installed redistributables satisfy missing imports.
WINDOWS_DLLS = {name + ".dll" for name in """
advapi32 authz avicap32 bcrypt bcryptprimitives combase comctl32 comdlg32 coremessaging
crypt32 d2d1 d3d11 d3d12 d3d9 dbghelp dnsapi dwmapi dwrite dxgi gdi32 icuuc imagehlp imm32
iphlpapi kernel32 mpr mscms msvcrt ncrypt netapi32 ntdll ole32 oleaut32 pdh powrprof propsys
psapi rpcrt4 secur32 setupapi shell32 shlwapi uiautomationcore user32 userenv uxtheme
version winhttp winmm ws2_32 wtsapi32
""".split()}

# These include plugins loaded by path, invisible to a PE import-table scan.
RUNTIME = {"_internal/" + name for name in """
python313.dll python3.dll msvcp140.dll vcruntime140.dll vcruntime140_1.dll
windows_capture/windows_capture.pyd cv2/cv2.pyd
pyside6/qt6core.dll pyside6/qt6gui.dll pyside6/qt6widgets.dll
pyside6/plugins/platforms/qwindows.dll pyside6/plugins/platforms/qoffscreen.dll
onnxruntime/capi/onnxruntime.dll onnxruntime/capi/onnxruntime_pybind11_state.pyd
onnxruntime/capi/onnxruntime_providers_shared.dll
""".split()}
PRIVATE = {"user_data", ".git", ".venv", "__pycache__", "evidence", "diagnostics",
           "calibration.json", "settings.json", "instance.lock", "builds.lock", ".env",
           "auth.json", "session.json", "logs", "backups"}


class Failure(Exception):
    """Safe diagnostic code. Never add file paths or exception messages."""


def require(ok, code):
    if not ok:
        raise Failure(code)


def check_member(info, root, seen):
    parts = info.filename.split("/")
    require(info.orig_filename == info.filename and len(parts) > 1 and parts[0] == root
            and all(p not in ("", ".", "..") and "\\" not in p and ":" not in p and not ntpath.isreserved(p)
                    for p in parts), "unsafe_path")
    require(not stat.S_ISLNK(info.external_attr >> 16) and not info.flag_bits & 1, "invalid_member")
    relative = "/".join(parts[1:])
    key = relative.casefold()
    require(key not in seen, "duplicate_member")
    seen.add(key)
    require(PRIVATE.isdisjoint(key.split("/"))
            and not key.endswith((".log", ".bak", ".tmp", ".db", ".sqlite", ".sqlite3", ".dmp"))
            and not re.search(r"(^|/)builds[-_.].*(manifest|journal|backup)", key), "user_data")
    return relative


def inspect_pe(data, main, imports):
    with pefile.PE(data=data, fast_load=True) as pe:
        require(pe.FILE_HEADER.Machine == 0x8664 and pe.OPTIONAL_HEADER.Magic == 0x20B, "wrong_arch")
        pe.parse_data_directories(directories=[1, 2, 13] if main else [1, 13])
        for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            imports.update(row.dll.decode("ascii").lower() for row in getattr(pe, table, []))
        if main and getattr(pe, "VS_FIXEDFILEINFO", None):
            version = pe.VS_FIXEDFILEINFO[0]
            require((version.FileVersionMS, version.FileVersionLS) ==
                    (version.ProductVersionMS, version.ProductVersionLS), "different_product_version")
            return ".".join(str(i) for x in (version.FileVersionMS, version.FileVersionLS)
                            for i in (x >> 16, x & 65535))


def archive_version(name):
    match = re.fullmatch(r"Haikesi-([0-9]+\.[0-9]+\.[0-9]+(?:-rc\.[0-9]+)?)-win-x64\.zip", name)
    require(match, "archive_name")
    try:
        return match[1], ".".join(map(str, windows_version(match[1])))
    except ValueError as exc:
        raise Failure("archive_name") from exc


def verify(archive, report):
    report["version"], expected = archive_version(archive.name)
    with archive.open("rb") as stream:
        report["archive_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        stream.seek(0)
        with zipfile.ZipFile(stream) as package:
            files, binaries, imports, seen = {}, [], set(), set()
            inventory = None
            for info in package.infolist():
                name = check_member(info, archive.stem, seen)
                data = package.read(info)  # Includes CRC validation for every entry.
                require(name == "Haikesi.exe" or name.startswith("_internal/"), "unexpected_top_level")
                require(not name.lower().endswith((".cmd", ".ps1", ".bat", ".lnk"))
                        and not name.startswith(("_internal/verification/", "_internal/docs/")), "non_runtime_file")
                if name == "_internal/FILES.sha256":
                    inventory = data.decode("utf-8").splitlines()
                    continue
                files[name] = hashlib.sha256(data).hexdigest()
                if name.lower().endswith((".dll", ".exe", ".pyd")):
                    binaries.append(name.rsplit("/", 1)[-1].lower())
                    version = inspect_pe(data, name == "Haikesi.exe", imports)
                    if name == "Haikesi.exe":
                        report["file_version"] = version
    require(not any(path[:i] in seen for path in seen for i, char in enumerate(path) if char == "/"),
            "file_directory_conflict")
    report.update(crc_verified=len(seen), amd64_binaries=len(binaries))
    require(inventory, "missing_inventory")
    remaining = files.copy()
    for line in inventory:
        digest, separator, name = line.partition("  ")
        require(separator and remaining.pop(name, None) == digest.lower(), "manifest_mismatch")
    require(not remaining, "unlisted_files")
    report["files_verified"] = len(files)
    require("Haikesi.exe" in files, "missing_executable")
    report["missing_runtime"] = sorted(RUNTIME - seen)
    require(not report["missing_runtime"], "missing_runtime")
    external = imports - set(binaries)
    unresolved = {dll for dll in external - WINDOWS_DLLS if not dll.startswith(("api-ms-win-", "ext-ms-win-"))}
    report.update(imports=len(imports), system_imports=len(external - unresolved),
                  unresolved_imports=len(unresolved))
    require(not unresolved, "unresolved_imports")
    require(report["file_version"] == expected, "incorrect_file_version")
    require({"_internal/THIRD_PARTY.md", "_internal/licenses/AramHex/LICENSE.txt",
             "_internal/licenses/Python/LICENSE.txt", "_internal/resources/aramhex/LICENSE.txt",
             "_internal/resources/aramhex/NOTICE.txt", "_internal/resources/aramhex/snapshot.json"} <= files.keys(), "missing_notices")
    report["passed"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = {"scope": "static_portable_zip", "passed": False}
    if args.output.suffix.lower() != ".json" or args.output.resolve() == args.archive.resolve():
        print("invalid_report_destination")
        return 1
    try:
        verify(args.archive, report)
    except Exception as exc:
        report["error"] = str(exc) if isinstance(exc, Failure) else type(exc).__name__
    print(json.dumps(report))
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    except OSError:
        print("report_write_failed")
        return 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
