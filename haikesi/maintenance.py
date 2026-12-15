"""Local diagnostics and user-initiated program updates. No automatic uploads."""
from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QTabWidget, QTextBrowser, QVBoxLayout)

from . import __version__, updater
from .capture_status import INTEGRITY_NAMES
from .game import _game_root
from .runtime import resources
from .updater import append_log, read_update_log

CAPTURE = {
    "WAITING": "等待游戏窗口",
    "READY": "已验证游戏窗口，等待画面",
    "READY_WITH_DIAGNOSTIC": "已验证游戏窗口，请留意权限提示",
    "FRAME_READY": "最近一次窗口采集成功",
    "TARGET_HIDDEN": "恢复游戏窗口后再试",
    "TARGET_BACKGROUND": "切回前台游戏窗口后继续识别",
    "TARGET_CLOSED": "等待游戏窗口",
    "TARGET_ACCESS_DENIED": "Windows 拒绝读取窗口身份，请检查游戏和助手是否在同一桌面运行",
    "TARGET_CAPTURE_EXCLUDED": "游戏窗口限制采集，助手已暂停识别",
    "TARGET_OUTSIDE_MONITORS": "请把游戏窗口完整移回显示器内",
    "CAPTURE_ACCESS_DENIED": "Windows 拒绝窗口采集，请检查游戏和助手是否以相同权限运行",
    "CAPTURE_DPI_UNAWARE": "请通过正式入口重新启动助手",
    "CAPTURE_TIMEOUT": "窗口采集超时，请恢复游戏前台后重试",
    "CAPTURE_BACKEND_FAILED": "窗口采集服务不可用，请尝试重启助手",
    "CAPTURE_EMPTY_FRAME": "未收到有效画面，请检查窗口是否可见",
    "CAPTURE_WAITING_FRAMES": "正在等待游戏画面",
    "OCR_UNAVAILABLE": "中文识别不可用，请检查随包模型",
    "UNKNOWN": "窗口状态尚未确认，请查看主窗口提示",
}
_MODELS = ("ch_ppocr_mobile_v2.0_cls_mobile.onnx", "PP-OCRv6_det_small.onnx",
           "PP-OCRv6_rec_small.onnx")
_PAUSED = "对局或数据任务进行中，程序更新已暂停。结束后请手动重试。"


def _writable(path: Path) -> bool:
    try:
        with tempfile.NamedTemporaryFile(dir=path, prefix=".haikesi-test-") as probe:
            probe.write(b"ok")
            probe.flush()
        return True
    except OSError:
        return False


def _capture_summary(status):
    # Never copy safe_details(), warnings, exception text, process identity or geometry.
    if status is None:
        return None
    code = getattr(status, "code", None)
    target = getattr(status, "target", None)
    level = getattr(getattr(target, "process", None), "integrity", None)
    return {"code": code if type(code) is str and code in CAPTURE else "UNKNOWN",
            "allowed": getattr(status, "allowed", False) is True,
            "target_integrity": INTEGRITY_NAMES.get(level, "未知") if type(level) is int else "未知"}


def _local_game_root(value):
    if not value:
        return None
    try:
        path = Path(value)
        if os.name == "nt":
            import ctypes
            if (not path.is_absolute() or len(path.drive) != 2
                    or ctypes.WinDLL("kernel32").GetDriveTypeW(path.anchor) != 3):
                return None
        return _game_root(path)
    except (ValueError, OSError, TypeError):
        return None


def environment_report(directory: Path, settings=None, capture_status=None, store=None) -> dict:
    """All output fields are fixed choices, booleans or bounded system facts."""
    directory = Path(directory)
    level = updater.integrity()
    value = settings.get("game_root") if settings is not None else None
    game = _local_game_root(value)
    frozen = bool(getattr(sys, "frozen", False))
    app = Path(sys.executable).parent
    installed = frozen and (app / "_uninstall" / "unins000.dat").is_file()
    temp_ok, space = False, None
    try:
        temp = Path(tempfile.gettempdir())
        temp_ok = _writable(temp)
        space = shutil.disk_usage(temp).free // (1024**3)
    except OSError:
        pass
    model_root = resources() / "models"
    models = all((model_root / name).is_file() and (model_root / name).stat().st_size > 0
                 for name in _MODELS)
    data_ok = None
    if store is not None:
        try:
            data_ok = bool(store.heroes() and store.augments() and store.items())
        except (ValueError, KeyError, AttributeError, OSError, TypeError):
            data_ok = False
    return {
        "schema": 1, "app_version": __version__,
        "windows_build": sys.getwindowsversion().build if os.name == "nt" else None,
        "architecture_bits": 64 if sys.maxsize > 2**32 else 32,
        "install_kind": "安装版" if installed else "便携版" if frozen else "源码运行",
        "install_label_ok": updater.safe_label(app) if frozen else None,
        "state_directory_writable": _writable(directory),
        "temp_directory_writable": temp_ok, "temp_free_gib": space,
        "process_integrity": INTEGRITY_NAMES.get(level, "未知"),
        "update_integrity_ok": level is not None and 0x2000 <= level < 0x3000,
        "game_path_configured": bool(value), "game_path_valid": game is not None,
        "capture": _capture_summary(capture_status), "network_involved": False,
        "models_present": models, "local_data_available": data_ok,
    }


def describe(report):
    def result(flag, good, bad):
        return "未检测" if flag is None else good if flag else bad

    build = report["windows_build"]
    lines = [
        f"海克斯助手  v{report['app_version']}   ·   {report['install_kind']}",
        f"Windows 内部版本  {build or '未知'}    ·    {report['architecture_bits']} 位",
        f"助手权限    {report['process_integrity']}",
    ]
    if not build or build < 19041 or report["architecture_bits"] != 64:
        lines.append("请使用 Windows 10 2004 或更高版本的 64 位系统。")
    if not report["update_integrity_ok"]:
        lines.append("程序安装已暂停。请在本机以普通用户权限运行，无需管理员权限。")
    if report["install_label_ok"] is False:
        lines.append("安装目录权限异常，建议退出后在本机用户目录重新安装。")
    path = "自动查找，未指定目录"
    if report["game_path_configured"]:
        path = result(report["game_path_valid"], "已找到游戏程序", "未找到，请在设置中选择本机游戏目录")
    lines += [
        "", "游戏目录    " + path,
        "中文识别模型    " + result(report["models_present"], "文件齐全", "文件缺失，请重新安装"),
        "本地数据    " + result(report["local_data_available"], "可读取", "不可用，请检查随包数据"),
        "设置与缓存    " + result(report["state_directory_writable"], "可写", "无法写入，请检查用户目录权限"),
        "临时目录    " + result(report["temp_directory_writable"], "可写", "无法写入，请检查临时目录权限"),
    ]
    if report["temp_free_gib"] is not None:
        lines.append(f"临时盘可用空间    约 {report['temp_free_gib']} GB")
    capture = report["capture"]
    lines += ["", "最近采集状态    " + (CAPTURE[capture["code"]] if capture else "暂无记录")]
    if capture and capture["target_integrity"] != "未知":
        lines.append("游戏权限    " + capture["target_integrity"])
    lines += ["", "检测仅查看本地环境和最近的窗口状态，不主动截屏。"]
    return "\n".join(lines)


def export_feedback(directory: Path, *, capture_status=None, settings=None, store=None) -> Path:
    """Export only a freshly generated allowlisted report. Never read existing logs."""
    directory = Path(directory)
    feedback = directory / "feedback"
    feedback.mkdir(parents=True, exist_ok=True)
    if feedback.is_symlink() or feedback.is_junction():
        raise OSError("反馈目录不可用。")
    report = environment_report(directory, settings, capture_status, store)
    with tempfile.NamedTemporaryFile(dir=feedback, delete=False, suffix=".zip",
                                     prefix=time.strftime("Haikesi-%Y%m%d-%H%M%S-")) as stream:
        path = Path(stream.name)
        try:
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("environment.json", json.dumps(report, ensure_ascii=False, indent=2))
        except Exception:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    return path


class MaintenanceDialog(QDialog):
    """The UI owns decisions and timers. Workers never touch Qt widgets."""

    def __init__(self, parent, store, directory: Path, settings, in_game, on_quit, offline=False):
        super().__init__(parent)
        self.store, self.directory, self.settings = store, Path(directory), settings
        self.in_game, self.on_quit, self.offline = in_game, on_quit, offline
        self._jobs = queue.SimpleQueue()
        self._task = None
        self._cancel = threading.Event()
        self._release = self._installer = None
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)
        self.finished.connect(self._closed)
        self.setWindowTitle("维护与更新 · 海克斯助手")
        self.resize(690, 550)
        layout = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        self.output, self.notes, self.log = QTextBrowser(), QTextBrowser(), QTextBrowser()
        for widget, text in ((self.output, "环境检测"), (self.notes, "版本说明"), (self.log, "本地更新记录")):
            widget.setOpenLinks(False)
            self.tabs.addTab(widget, text)
        layout.addWidget(self.tabs)
        self.notes.setPlainText(
            f"当前版本  v{__version__}\n\n2.0.0 新功能\n"
            "· 选人预览、阵容补位、强化联动与重随提示\n"
            "· 游戏内商店购买建议、材料进度和阵容提示\n"
            "· 五杀摇滚技能建议、强化图鉴与本机复盘\n"
            "· 候选框定制、标题与图标联合识别、托盘和环境检测\n\n"
            "仅手动检查和升级时访问 GitHub 官方仓库。\n"
            f"{updater.HOME}\n\n确认后下载安装包，核对 SHA-256、文件版本和产品版本。"
            "校验通过后由你确认是否退出并打开安装向导。便携版将另行安装，保留原目录。")
        self._show_log()
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        privacy = QLabel("反馈包只含环境摘要，不含截图、日志、账号或路径，仅保存在本机。")
        privacy.setObjectName("muted")
        privacy.setWordWrap(True)
        layout.addWidget(privacy)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.environment = QPushButton("刷新检测")
        self.feedback = QPushButton("导出脱敏反馈包")
        self.folder = QPushButton("打开目录")
        self.folder.hide()
        self.action = QPushButton("检查程序更新")
        self.action.setObjectName("primary")
        self.cancel = QPushButton("取消")
        self.cancel.hide()
        for button, callback in ((self.environment, self.refresh_environment),
                                 (self.feedback, self.save_feedback), (self.folder, self._open_folder),
                                 (self.cancel, self._stop), (self.action, self.check_update)):
            button.setAutoDefault(False)
            row.addWidget(button)
            button.clicked.connect(callback)
        self.refresh_environment()

    def _show_log(self):
        lines = read_update_log(self.directory)
        self.log.setPlainText("\n".join(reversed(lines)) or "暂无程序更新记录。")

    def _record(self, event):
        append_log(self.directory, event, self._release.number if self._release else __version__)
        self._show_log()

    def _closed(self):
        self._reset("")

    def _blocked(self):
        controller = getattr(self.parent(), "controller", None)
        return self.offline or self.in_game() or any(
            getattr(controller, flag, False) for flag in ("updating", "builds_busy"))

    def _busy(self, state):
        self.feedback.setEnabled(not state and not self._release)
        self.environment.setEnabled(not state and not self._release)
        self.action.setEnabled(not self.offline and not state)
        self.cancel.setVisible(self._task in ("check", "download") or self._release is not None)
        self.progress.setVisible(state)

    def _start(self, task, work):
        self._task = task
        self._cancel = token = threading.Event()
        events = self._jobs
        self._busy(True)
        self.progress.setRange(0, 0)
        self._timer.start()

        def run():
            try:
                value = work(token)
            except updater.UpdateError as exc:
                events.put((token, "error", str(exc)))
            except Exception:
                events.put((token, "error", "操作未完成，请检查网络、磁盘空间和目录权限。"))
            else:
                events.put((token, "done", value))
        threading.Thread(target=run, daemon=True, name="maintenance-" + task).start()

    def _reset(self, text, event=None):
        if event:
            self._record(event)
        self._timer.stop()
        self._cancel.set()
        if self._installer:
            updater.discard_download(self._installer)
        self._task = self._release = self._installer = None
        self.action.setText("检查程序更新")
        self.status.setText(text)
        self._busy(False)

    def _stop(self):
        self._reset("程序更新已取消，未执行安装。", "cancel")

    def _poll(self):
        if (self._task in ("check", "download") or self._release) and self._blocked():
            self._reset(_PAUSED, "busy")
            return
        while not self._jobs.empty():
            token, kind, value = self._jobs.get_nowait()
            if token is not self._cancel or token.is_set():
                continue
            if kind == "progress":
                self.progress.setRange(0, 100)
                self.progress.setValue(value)
                continue
            task, self._task = self._task, None
            if kind == "error":
                self._reset(value, "failed" if task in ("check", "download") else None)
                return
            if task == "environment":
                self.output.setPlainText(describe(value))
                self._reset("离线模式已停用程序更新。" if self.offline else "环境检测完成。程序更新需手动检查。")
            elif task == "feedback":
                self.folder.show()
                self._reset(f"已保存到 {value}，未上传。")
            elif task == "check":
                self._release = value
                self.notes.setPlainText(
                    f"当前版本  v{__version__}    ·    GitHub 正式版  v{value.number}\n"
                    f"安装包  {value.size / 1024**2:.1f} MB\nSHA-256  {value.sha256}\n\n"
                    f"{value.notes or '本次发布未提供版本说明。'}")
                self.tabs.setCurrentWidget(self.notes)
                if not value.newer:
                    self._reset("当前版本无需更新。", "current")
                else:
                    self._record("found")
                    self.status.setText(f"发现 v{value.number}。确认下载后只做校验，安装前会再次询问。")
                    self.action.setText("确认下载")
                    self._busy(False)
            elif task == "download":
                self._installer = value
                self._record("verified")
                self.status.setText("哈希与版本校验通过。确认后将退出助手并打开安装向导。便携版将另行安装。")
                self.action.setText("退出并安装")
                self._busy(False)
            return

    def refresh_environment(self):
        if self._task:
            return
        self._reset("正在检查本地环境…")
        self.tabs.setCurrentWidget(self.output)
        self._local_work("environment", environment_report)

    def _local_work(self, task, function):
        capture = getattr(getattr(self.parent(), "controller", None), "capture_diagnostic", None)
        settings = {"game_root": self.settings.get("game_root")} if self.settings else {}
        directory, store = self.directory, self.store
        self._start(task, lambda _: function(directory, settings=settings, capture_status=capture, store=store))

    def save_feedback(self):
        if not self._task:
            self._reset("正在生成脱敏反馈包…")
            self._local_work("feedback", export_feedback)

    def _open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory / "feedback")))

    def check_update(self):
        if self._task or self.offline:
            return
        if self._blocked():
            self._reset(_PAUSED, "busy")
            return
        if self._installer:
            try:
                updater.schedule_install(self._installer, self._release)
            except (updater.UpdateError, OSError) as exc:
                self._reset(str(exc) if isinstance(exc, updater.UpdateError)
                            else "无法启动更新助手。请稍后重试。", "failed")
                return
            self._record("schedule")
            self._installer = None  # The helper takes ownership after confirmation.
            self.accept()
            self.on_quit()
        elif self._release:
            release, jobs = self._release, self._jobs
            self._record("download")
            self.status.setText("正在下载安装包并校验 SHA-256 和程序版本…")

            def download(token):
                def progress(done, size):
                    jobs.put((token, "progress", int(100 * done / size)))
                return updater.download(release, token, progress)
            self._start("download", download)
        else:
            self._record("check")
            self.status.setText("正在检查 GitHub 正式版…")
            self._start("check", updater.check_latest)
