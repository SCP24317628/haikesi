"""Local diagnostics and user-initiated program updates. No automatic uploads."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QStackedWidget, QTabWidget, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import __version__, updater
from .capture_status import INTEGRITY_NAMES
from .game import _game_root
from .runtime import resources
from .theme import HexBackdrop, dark_caption, sigil
from .updater import append_log, read_update_log

CAPTURE = {
    "WAITING": "等待游戏开始，进入对局后再看提示",
    "READY": "已找到游戏窗口，正在等待画面",
    "READY_WITH_DIAGNOSTIC": "已找到游戏窗口，正在等待画面",
    "FRAME_READY": "上次已成功读取画面",
    "TARGET_HIDDEN": "请恢复游戏窗口，保持画面可见",
    "TARGET_BACKGROUND": "切回游戏即可继续识别",
    "TARGET_CLOSED": "游戏已关闭，等待下一局",
    "TARGET_ACCESS_DENIED": "无法读取游戏窗口，请在同一桌面打开游戏和助手",
    "TARGET_CAPTURE_EXCLUDED": "游戏限制了画面读取，仍可在「英雄攻略」查看推荐",
    "TARGET_OUTSIDE_MONITORS": "请把游戏窗口完整移回显示器内",
    "CAPTURE_ACCESS_DENIED": "无法读取画面，请用同一账户正常打开游戏和助手",
    "CAPTURE_DPI_UNAWARE": "请退出助手，再从快捷方式或程序图标打开",
    "CAPTURE_TIMEOUT": "未能及时读到画面，请切回游戏后再试",
    "CAPTURE_BACKEND_FAILED": "暂时无法读取画面，请重启助手后再试",
    "CAPTURE_EMPTY_FRAME": "未读到画面，请保持游戏窗口可见",
    "CAPTURE_WAITING_FRAMES": "正在等待游戏画面",
    "OCR_UNAVAILABLE": "暂时无法识别中文，请重新安装助手",
    "UNKNOWN": "窗口状态尚未确认，请查看主窗口提示",
}
_MODELS = ("ch_ppocr_mobile_v2.0_cls_mobile.onnx", "PP-OCRv6_det_small.onnx",
           "PP-OCRv6_rec_small.onnx")
_PAUSED = "更新已暂停。请等对局或数据更新结束后再试。"
_MANUAL = "可以正常下载。下载完成后，请手动运行安装包。"
_UNAVAILABLE = "当前无法使用内置更新，请从项目发布页下载安装包。"
_NO_FOLDER = "无法使用更新文件夹。"
_NETWORK = "连接更新服务失败，请检查网络后重试。"


def _public_notes(notes: str) -> str:
    """Older release notes can mix shortcut instructions and unrelated changes."""
    private = re.compile(r"(?<![a-z0-9])F[678](?![a-z0-9])|简报|队聊|补发|全队可见|逐楼发送|"
                         r"关闭聊天框|局内消息|队友收件|阵容教练|教练建议|对方排名|所有人频道|/(?:team|all)\b", re.IGNORECASE)
    kept = []
    hidden_section = 0
    for line in notes.splitlines():
        heading = re.match(r"^(#{1,6})\s", line)
        if hidden_section and (not heading or len(heading[1]) > hidden_section):
            continue
        if heading:
            hidden_section = len(heading[1]) if private.search(line) else 0
            if hidden_section:
                continue
        if private.search(line):
            sentences = re.split(r"(?<=[。！？])", line)
            # Drop any continuation instructions if the whole bullet is about a shortcut.
            if private.search(sentences[0]):
                continue
            line = "".join(part for part in sentences if not private.search(part))
        if line.strip() or kept and kept[-1].strip():
            kept.append(line)
    return "\n".join(kept).strip()


def _failure(task, error):
    """Keep operational details, local paths and unexpected exception text off screen."""
    if task == "environment":
        return "未能完成检测，请重新打开助手后再试。"
    if task == "feedback":
        return "未能保存问题报告，请检查磁盘空间和文件夹的写入权限。"
    if isinstance(error, updater.UpdateError):
        text = str(error)
        if text == updater.LOW_HINT:
            return "当前无法安装新版。请用普通账户在本机重新安装助手。"
        if "普通用户权限" in text or "Windows 权限级别" in text:
            return _UNAVAILABLE
        if "空间不足" in text:
            return "磁盘空间不足，请清理空间后再下载。"
        if "目录" in text and "网络" not in text:
            return _NO_FOLDER
        if "网络" in text or "超时" in text or "无法从 GitHub" in text:
            return _NETWORK
        if "限制访问" in text:
            return "更新服务繁忙，请稍后重试。"
    if task == "check":
        return "暂时无法确认最新版本，请稍后再试。"
    if task == "download":
        return "安装包未通过验证，请稍后重新下载。"
    return "未能打开安装向导，请重新检查更新。"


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
        "update_integrity_ok": bool((level is not None and 0x2000 <= level < 0x3000)
                                    or (installed and updater.installed_dir())),
        "game_path_configured": bool(value), "game_path_valid": game is not None,
        "capture": _capture_summary(capture_status), "network_involved": False,
        "models_present": models, "local_data_available": data_ok,
    }


def describe(report):
    """Present only the checks that can guide a player. Raw facts stay in the local export."""
    path = "自动查找。如需指定位置，在「设置」中选择游戏的 Game 文件夹"
    if report["game_path_configured"]:
        path = "已找到游戏" if report["game_path_valid"] else "未找到游戏，请在「设置」中重新选择 Game 文件夹"
    capture = report["capture"]
    checks = [
        ("游戏画面", CAPTURE[capture["code"]] if capture else "暂无识别记录，进入对局后请保持游戏窗口可见"),
        ("游戏目录", path),
        ("中文识别", "识别文件齐全" if report["models_present"] else "缺少识别文件，请重新安装助手"),
    ]
    available = report["local_data_available"]
    if available is not None:
        checks.append(("推荐数据", "英雄、强化和装备资料可用" if available else "资料不完整，请回到主窗口点「更新数据」"))
    writable = report["state_directory_writable"]
    checks.append(("本机保存", "可以保存设置和收藏" if writable else "无法保存设置和收藏，请检查可用空间或重新安装助手"))
    if report["install_label_ok"] is False:
        checks.append(("程序更新", "暂时无法安装新版，请用普通账户在本机重新安装助手。"))
    elif not report["update_integrity_ok"]:
        checks.append(("程序更新", _MANUAL if report.get("process_integrity") == INTEGRITY_NAMES[0x3000]
                       else _UNAVAILABLE))
    # The row labels and messages are exclusively local strings, never raw report fields.
    return "".join(
        f'<p style="margin:8px 4px 12px"><b style="color:#efd196;font-size:14px">{title}</b>'
        f'&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<span style="font-size:14px">{message}</span></p>'
        for title, message in checks
    )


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


_HELP_STYLE = """
QFrame#guideCard {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #103046, stop:1 #0c2233);
    border: 1px solid #244657; border-radius: 8px;
}
QLabel#guideTitle { color:#efd196; font-size:18px; font-weight:700; }
QLabel#guideText { color:#d3e4eb; font-size:14px; }
QLabel#guideKey {
    color:#5fe4ef; background:#0c2c3e; border:1px solid #296073;
    border-bottom-width:3px; border-radius:5px; padding:4px 10px; font-weight:600;
}
QLabel#guideMessage { color:#5fe4ef; font-size:14px; }
QTabWidget#guideTabs::pane { background:transparent; border:none; border-top:1px solid #244657; }
QTabWidget#guideTabs QTabBar::tab { padding:9px 20px; font-size:14px; }
QWidget#guidePage, QTabWidget#guideTabs QStackedWidget { background:transparent; }
"""


def _label(text, name, *, wrap=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    label.setObjectName(name)
    return label


def _icon(kind, size):
    icon = QLabel()
    icon.setPixmap(sigil(kind, size))
    icon.setFixedSize(size, size)
    icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return icon


def _card(kind, title, body, *, hero=False):
    frame = QFrame()
    frame.setObjectName("guideCard")
    layout = QVBoxLayout(frame) if hero else QHBoxLayout(frame)
    layout.setContentsMargins(16, 12, 16, 12)
    layout.setSpacing(10)
    heading = _label(title, "guideTitle")
    copy = _label(body, "guideText", wrap=True)
    text = QVBoxLayout()
    text.setSpacing(8)
    text.addWidget(heading)
    text.addWidget(copy)
    if hero:
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        copy.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addStretch()
    layout.addWidget(_icon(kind, 68 if hero else 50), 0, Qt.AlignmentFlag.AlignCenter)
    layout.addLayout(text, 0 if hero else 1)
    if hero:
        layout.addStretch()
    else:
        layout.setAlignment(text, Qt.AlignmentFlag.AlignVCenter)
    return frame


def _button(text, action):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.clicked.connect(action)
    return button


class MaintenanceDialog(QDialog):
    """The UI owns decisions and timers. Workers never touch Qt widgets."""

    def __init__(self, parent, store, directory: Path, settings, in_game, on_quit, offline=False):
        super().__init__(parent)
        self.store, self.directory, self.settings = store, Path(directory), settings
        self.program = getattr(getattr(parent, "controller", None), "program_update", None)
        if self.program and not parent.options["auto_program_update"]:
            self.program = None
        self.in_game, self.on_quit, self.offline = in_game, on_quit, offline
        self._jobs = queue.SimpleQueue()
        self._handoff = threading.Lock()
        self._pending_download = None
        self._task = None
        self._cancel = threading.Event()
        self._release = self._installer = None
        self._manual = False
        self._browser = False
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._poll)
        self.finished.connect(self._closed)
        self.setWindowTitle("帮助与更新")
        dark_caption(self)
        self.setMinimumWidth(740)
        self.resize(860, 525)
        self.setStyleSheet(_HELP_STYLE)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        backdrop = HexBackdrop()
        root.addWidget(backdrop)
        layout = QVBoxLayout(backdrop)
        layout.setContentsMargins(24, 18, 24, 22)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        header.addWidget(_icon("help", 54))
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(_label("帮助与更新", "title"))
        version = f"海克斯助手   v{__version__}" + ("   ·   离线模式" if offline else "")
        heading.addWidget(_label(version, "muted"))
        header.addLayout(heading)
        header.addStretch()
        self.details = _button("版本详情", self._release_details)
        self.cancel = _button("取消", self._stop)
        self.action = _button("检查新版", self.check_update)
        self.action.setObjectName("primary")
        self.action.setToolTip("离线模式下无法更新程序" if offline else "在对局外检查新版本，确认下载后按提示升级。")
        for button in self.details, self.cancel, self.action:
            header.addWidget(button)
        layout.addLayout(header)
        self.status = _label("", "guideMessage", wrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setFixedHeight(5)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("guideTabs")
        layout.addWidget(self.tabs, 1)
        self._guide()
        self._questions()
        self._highlights()
        self._support()
        self._busy(False)
        if self.program and (self.program.pending or self.program.staged):
            number = self.program.pending[1].number if self.program.pending else ""
            self._message(f"新版 {number} 已就绪，可直接点击“立即更新”。")
            self.action.setText("立即更新")

    def _page(self, name):
        page = QWidget()
        page.setObjectName("guidePage")
        self.tabs.addTab(page, name)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(12)
        return layout

    def _guide(self):
        page = self._page("快速上手")
        steps = QHBoxLayout()
        steps.setSpacing(12)
        for item in (
            ("hero", "选英雄", "英雄胜率仅自己可见\n左侧己方，顶部可用英雄"),
            ("card", "挑强化", "看评级、排名和持有胜率\n五杀摇滚看技能候选卡"),
            ("shop", "买装备", "按 P 在商店上方看出装\n拿到命运后左侧看首件"),
        ):
            steps.addWidget(_card(*item, hero=True), 1)
        page.addLayout(steps, 1)
        page.addWidget(_label("游戏内操作", "guideTitle"))
        keys = QGridLayout()
        keys.setHorizontalSpacing(14)
        keys.setVerticalSpacing(9)
        for index, (key, purpose) in enumerate((
            ("Tab", "按住看记分板，旁边显示本局速览，松开即收起"),
            ("P", "打开游戏商店，查看常规出装和命运首件"),
        )):
            badge = _label(key, "guideKey")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            keys.addWidget(badge, index, 0)
            keys.addWidget(_label(purpose, "guideText", wrap=True), index, 1)
        keys.setColumnStretch(1, 1)
        page.addLayout(keys)

    def _questions(self):
        grid = QGridLayout()
        grid.setSpacing(12)
        for index, item in enumerate((
            ("card", "看不到强化提示？", "已暂停就点「继续识别」。\n回到游戏主画面再试。\n全屏时可试试无边框窗口。"),
            ("shop", "没看到命运首件？", "选中后按 P 看商店两侧。\n只看到候选时不会显示。\n佛耶戈本期暂无样本。"),
            ("hero", "没认出英雄？", "断连时先在主窗口顶部搜索英雄。\n选择只用于查看资料，客户端恢复连接后\n会自动以游戏状态为准。"),
            ("book", "已选强化没记上？", "在主窗口「本局强化」搜卡名，\n点「记为已选」。回到游戏后\n按住 Tab 看强化联动。"),
        )):
            grid.addWidget(_card(*item), index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._page("常见问题").addLayout(grid)

    def _highlights(self):
        page = self._page("版本亮点")
        for item in (
            ("battle", "本局速览", "按住 Tab 看英雄优选、下轮品质概率和强化联动。设置里可选左侧或右侧。"),
            ("book", "五杀摇滚", "技能候选卡直接显示本英雄的持有胜率。开局和 18 级合并统计，无法据此推算出牌概率。"),
            ("hero", "命运之武器", "确认拿到后，首件提示会短暂显示 8 秒。按 P 打开商店，上方保留常规出装，左侧同时列出有记录的首件选项。"),
        ):
            page.addWidget(_card(*item), 1)

    def _support(self):
        page = self._page("问题排查")
        row = QHBoxLayout()
        self.environment = _button("开始检测", self.refresh_environment)
        self.history = _button("查看更新记录", self._show_log)
        self.feedback = _button("保存问题报告", self.save_feedback)
        self.folder = _button("打开文件夹", self._open_folder)
        self.folder.hide()
        row.addWidget(self.environment)
        row.addWidget(self.history)
        row.addStretch()
        row.addWidget(self.feedback)
        row.addWidget(self.folder)
        page.addLayout(row)
        self.reports = QStackedWidget()
        self.reports.addWidget(_card("gear", "还没解决？试试本机检测",
                                     "检查游戏位置、推荐数据和上次识别情况。\n检测不会截屏，也不会联网。", hero=True))
        self.output, self.log = QTextBrowser(), QTextBrowser()
        for widget in self.output, self.log:
            widget.setOpenLinks(False)
            self.reports.addWidget(widget)
        page.addWidget(self.reports, 1)
        page.addWidget(_label("报告只保存在这台电脑上，不含截图、日志、账号或文件路径。", "muted", wrap=True))

    def _release_details(self):
        if not self._release:
            return
        release = self._release
        dialog = QDialog(self)
        dialog.setWindowTitle(f"版本详情 · v{release.number}")
        dark_caption(dialog)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.resize(660, 420)
        layout = QVBoxLayout(dialog)
        notes = QTextBrowser()
        notes.setOpenLinks(False)
        notes.setPlainText(f"v{release.number}   ·   {release.size / 1024**2:.1f} MB\n"
                           f"\n{_public_notes(release.notes) or '暂无版本说明。'}")
        layout.addWidget(notes)
        layout.addWidget(_button("返回", dialog.reject))
        dialog.open()

    def _show_log(self):
        lines = read_update_log(self.directory)
        self.log.setPlainText("\n".join(reversed(lines)) or "暂无程序更新记录。")
        self.reports.setCurrentWidget(self.log)

    def _record(self, event):
        append_log(self.directory, event, self._release.number if self._release else __version__)
        if self.reports.currentWidget() is self.log:
            self._show_log()

    def _message(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _closed(self):
        self._reset("")

    def _blocked(self):
        controller = getattr(self.parent(), "controller", None)
        return self.offline or self.in_game() or any(
            getattr(controller, flag, False) for flag in ("updating", "builds_busy"))

    def _busy(self, state):
        self.feedback.setEnabled(not state and not self._release)
        self.environment.setEnabled(not state and not self._release)
        self.history.setEnabled(self._task != "environment")
        self.details.setVisible(self._release is not None and not state)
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
            except Exception as exc:
                events.put((token, "error", _failure(task, exc)))
            else:
                if task != "download":
                    events.put((token, "done", value))
                    return
                # A close or game start can race the worker's final rename.
                # Exactly one side owns cleanup, even if Qt has stopped polling.
                with self._handoff:
                    if not token.is_set():
                        self._pending_download = value
                        events.put((token, "done", value))
                        return
                updater.discard_download(value)
        threading.Thread(target=run, daemon=True, name="maintenance-" + task).start()

    def _reset(self, text, event=None):
        if event:
            self._record(event)
        self._timer.stop()
        with self._handoff:
            self._cancel.set()
            pending, self._pending_download = self._pending_download, None
        if pending:
            updater.discard_download(pending)
        if self._installer:
            updater.discard_download(self._installer)
        self._task = self._release = self._installer = None
        self._manual = False
        self._browser = False
        self.action.setText("检查新版")
        self._message(text)
        self._busy(False)

    def _stop(self):
        self._reset("已取消更新。", "cancel")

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
                self._message(f"正在下载 v{self._release.number}   ·   {value}%" if value < 100
                              else "下载完成，正在验证安装包…")
                continue
            task, self._task = self._task, None
            if kind == "error":
                # Only an explicit click may open the validated release URL. Never
                # suggest bypassing a rejected package, version or hash check.
                if task == "download" and value in (_NO_FOLDER, _UNAVAILABLE, _NETWORK):
                    self._record("failed")
                    self._browser = True
                    self.action.setText("浏览器下载")
                    self._message(value + "可用浏览器下载本版安装包，下载时无需退出助手。")
                    self._busy(False)
                    return
                self._reset(value, "failed" if task in ("check", "download", "folder") else None)
                return
            if task == "environment":
                self.output.setHtml(describe(value))
                self.reports.setCurrentWidget(self.output)
                self.environment.setText("重新检测")
                self._reset("本机检测完成。")
            elif task == "feedback":
                self.folder.show()
                self._reset("问题报告已保存到本机。点「打开文件夹」查看。")
            elif task == "check":
                self._release = value
                if not value.newer:
                    self._reset("当前版本无需更新。", "current")
                else:
                    self._record("found")
                    self._manual = not self.program and updater.integrity() == 0x3000
                    next_step = ("下载完成后可在这里直接更新。" if self.program else
                                 "下载后可打开文件夹，手动运行安装包。" if self._manual else "下载后会再次请你确认安装。")
                    self._message(f"发现新版 v{value.number}   ·   {value.size / 1024**2:.1f} MB。{next_step}")
                    self.action.setText("确认下载")
                    self._busy(False)
            elif task == "download":
                with self._handoff:
                    self._installer, self._pending_download = self._pending_download, None
                downloaded = self._installer
                self._record("verified")
                if self.program:
                    self._installer = None
                    self.program.stage(self._release.number, pending=(downloaded, self._release))
                    self._pending_download = None
                    self._reset(f"新版 {self._release.number} 已就绪，可直接点击“立即更新”。")
                    self.action.setText("立即更新")
                    return
                if self._manual:
                    self._message("安装包已验证。确认后将退出助手并打开文件夹，请双击 Haikesi-Setup.exe 安装。")
                    self.action.setText("退出并打开文件夹")
                else:
                    self._message("安装包已验证。确认后会退出助手并打开安装向导，绿色版会保留在原处。")
                    self.action.setText("退出并安装")
                self._busy(False)
            elif task == "folder":
                # Only reveal a rechecked directory. An elevated assistant never
                # launches a downloaded executable, even after confirmation.
                self._installer = None  # Keep the verified file even if Explorer cannot open.
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(value))):
                    self._reset("未能打开文件夹，安装包已保留。复制下方路径到资源管理器，退出助手后双击安装包。\n"
                                + rf"%LOCALAPPDATA%\HaikesiPure\updates\{value.name}", "failed")
                    return
                self._record("folder")
                self.accept()
                self.on_quit()
            return

    def refresh_environment(self):
        if self._task or self._release:
            return
        self._reset("正在检查本机环境…")
        self._local_work("environment", environment_report)

    def _local_work(self, task, function):
        capture = getattr(getattr(self.parent(), "controller", None), "capture_diagnostic", None)
        settings = {"game_root": self.settings.get("game_root")} if self.settings else {}
        directory, store = self.directory, self.store
        self._start(task, lambda _: function(directory, settings=settings, capture_status=capture, store=store))

    def save_feedback(self):
        if not self._task and not self._release:
            self._reset("正在保存问题报告…")
            self._local_work("feedback", export_feedback)

    def _open_folder(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory / "feedback"))):
            self._message("未能打开文件夹，请尝试重新保存。")

    def check_update(self):
        if self.program and (self.program.active or self.program.staged):
            if self.program.staged or self.program.pending:
                number = (self.program.pending[1].number if self.program.pending else "")
                if self.program.pending and self.program.install_pending():
                    self._record("schedule")
                    self.accept()
                    self.on_quit()
                else:
                    self._message(f"新版 {number} 已就绪，点击“立即更新”即可自动完成安装。")
                    self.action.setText("立即更新")
                    self._busy(False)
            else:
                self._message("正在后台检查或预下载新版，可以继续使用助手。")
            return
        if self._task or self.offline:
            return
        if self._blocked():
            self._reset(_PAUSED, "busy")
            return
        if self._browser and self._release:
            if QDesktopServices.openUrl(QUrl(self._release.download_url)):
                self._reset("已交给浏览器下载。下载完成后，请退出助手并双击 Haikesi-Setup.exe 安装。", "browser")
            else:
                self._message("无法打开浏览器。请复制下方链接下载。\n" + self._release.download_url)
            return
        if self._installer:
            if self._manual:
                path, release = self._installer, self._release
                self._message("正在再次核对安装包…")
                self._start("folder", lambda _: updater.manual_install_folder(path, release))
                return
            try:
                updater.schedule_install(self._installer, self._release)
            except (updater.UpdateError, OSError) as exc:
                self._reset(_failure("install", exc), "failed")
                return
            self._record("schedule")
            self._installer = None  # The helper takes ownership after confirmation.
            self.accept()
            self.on_quit()
        elif self.program and (self.program.staged or self.program.pending):
            if self.program.install_pending():
                self._record("schedule")
                self.accept()
                self.on_quit()
            else:
                self._message("当前正在游戏，已保留更新。结束对局后再点击“立即更新”。")
        elif self._release:
            release, jobs = self._release, self._jobs
            self._record("download")
            self._message(f"正在下载并验证 v{release.number}…")

            def download(token):
                last = -1

                def progress(done, size):
                    nonlocal last
                    percent = 100 * done // size
                    if percent != last:
                        jobs.put((token, "progress", percent))
                        last = percent
                return updater.download(release, token, progress)
            self._start("download", download)
        else:
            self._record("check")
            self._message("正在检查新版本…")
            self._start("check", updater.check_latest)
