"""Run the ordinary EXE/Controller entry point using isolated writable user state.

No game input or screenshots are taken. Window creation and responsiveness prove
normal startup only; they do not establish shop or gameplay correctness.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

import psutil


def windows_for_pid(pid):
    user32 = ctypes.windll.user32
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    found = []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    @callback
    def inspect(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(1024)
            user32.GetWindowTextW(hwnd, title, len(title))
            if title.value.startswith("海克斯助手 · 纯净版"):
                found.append((int(hwnd), title.value))
        return True
    user32.EnumWindows(inspect, 0)
    return found


def own_children(parent, executable):
    children = []
    try:
        for child in parent.children():
            try:
                if Path(child.exe()).resolve() == executable:
                    children.append(child)
            except psutil.NoSuchProcess:
                pass
    except psutil.NoSuchProcess:
        pass
    return children


def stop_test(process, executable):
    if process.poll() is not None:
        return
    # The PyInstaller parent must have a chance to clean up its own files.
    try:
        children = own_children(psutil.Process(process.pid), executable)
        for child in children:
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        if children:
            process.wait(timeout=10)
    except (psutil.NoSuchProcess, subprocess.TimeoutExpired):
        pass
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def check_startup(executable, profile, report):
    temp = profile / "临时 解压"
    temp.mkdir()
    # --offline still supports local recognition. A build-time startup check
    # must not open a second capture session over a user's ongoing game.
    settings = profile / "HaikesiPure" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"paused": True}), encoding="utf-8")
    report["recognition_paused"] = True
    environment = dict(os.environ)
    environment.pop("QT_QPA_PLATFORM", None)
    environment.update(LOCALAPPDATA=str(profile), APPDATA=str(profile), USERPROFILE=str(profile),
                       HOME=str(profile), TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp),
                       PYINSTALLER_RESET_ENVIRONMENT="1")

    def launch():
        return subprocess.Popen([str(executable), "--offline", "--minimized"], cwd=executable.parent,
                                env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)

    started = time.monotonic()
    process = launch()
    report["process_id"] = process.pid
    hwnd = None
    try:
        parent = psutil.Process(process.pid)
        deadline = started + 60
        while time.monotonic() < deadline and process.poll() is None:
            for owner in [parent, *own_children(parent, executable)]:
                found = windows_for_pid(owner.pid)
                if found:
                    hwnd, title = found[0]
                    break
            if hwnd:
                break
            time.sleep(.05)
        if hwnd is None:
            raise RuntimeError("Normal entry point did not create the main window")
        onefile = owner.pid != process.pid
        extracted = set(temp.glob("_MEI*"))
        report.update(window_appeared_seconds=round(time.monotonic() - started, 3),
                      window_process_id=owner.pid, onefile=onefile, extraction_count=len(extracted))
        if onefile and len(extracted) != 1:
            raise RuntimeError("Onefile extraction not seen in isolated TEMP")
        # Let Controller timers and the first LCU poll run before checking.
        for _ in range(30):
            if process.poll() is not None:
                raise RuntimeError("Packaged process exited during startup observation")
            time.sleep(.1)
        user32 = ctypes.windll.user32
        user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                               wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                               ctypes.POINTER(ctypes.c_size_t)]
        user32.SendMessageTimeoutW.restype = wintypes.LPARAM
        reply = ctypes.c_size_t()
        if not owner.is_running() or (hwnd, title) not in windows_for_pid(owner.pid):
            raise RuntimeError("Test window disappeared before the responsiveness check")
        if not user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 2, 1500, ctypes.byref(reply)):
            raise RuntimeError("Main window did not respond to WM_NULL")
        user32.IsIconic.argtypes = [wintypes.HWND]
        report.update(main_window_title=title, visible=True, responsive=True,
                      minimized=bool(user32.IsIconic(hwnd)))
        if not report["minimized"]:
            raise RuntimeError("Minimized startup did not minimize the native window")
        repeated = launch()
        try:
            repeated.wait(timeout=60)
        finally:
            stop_test(repeated, executable)
        if (repeated.returncode != 0 or process.poll() is not None or not owner.is_running()
                or (hwnd, title) not in windows_for_pid(owner.pid) or not user32.IsIconic(hwnd)):
            raise RuntimeError("Second launch did not leave the original instance running")
        if set(temp.glob("_MEI*")) != extracted:
            raise RuntimeError("Duplicate launch left a temporary extraction")
        report["duplicate_suppressed"] = True
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        if not user32.PostMessageW(hwnd, 0x0010, 0, 0):
            raise RuntimeError("Cannot close test window")
        report["exit_code"] = process.wait(timeout=30)
        if report["exit_code"] != 0 or owner.is_running():
            raise RuntimeError("Application did not exit cleanly")
        report["mei_cleanup"] = not any(temp.glob("_MEI*"))
        if not report["mei_cleanup"]:
            raise RuntimeError("Temporary extraction remained after exit")
    finally:
        stop_test(process, executable)


def verify(executable: Path, output: Path):
    executable, output = executable.resolve(), output.resolve()
    if not executable.is_file() or executable.name != "Haikesi.exe" or output.suffix.lower() != ".json":
        raise ValueError("Expected a packaged Haikesi.exe and JSON report")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"ordinary_entrypoint": True, "offline_flag": True, "isolated_state": True,
              "gameplay_validation": False, "passed": False, "errors": []}
    try:
        with tempfile.TemporaryDirectory(prefix="hks-", dir=output.parent) as folder:
            check_startup(executable, Path(folder), report)
        report["passed"] = True
    except Exception as exc:
        report["errors"].append({"type": type(exc).__name__,
                                 "message": str(exc) if type(exc) is RuntimeError else "startup check failed"})
    finally:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.exe, args.output)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["passed"] else 1)
