"""One asynchronous stable-release check per installed application launch."""
from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from . import updater


def idle(controller):
    # Keep this helper for callers that need the full no-game state. The update
    # prompt itself uses a smaller guard so startup data polling cannot hide it.
    return (not controller.updating and not controller.builds_busy
            and controller.observed_state is not None
            and time.monotonic() - controller.observed_at < 4
            and all(not state.in_game and state.phase in ("Disconnected", "None", "Lobby", "EndOfGame")
                    for state in (controller.state, controller.observed_state))
            and not updater._game_running())


STARTUP_WINDOW = 10.


class ProgramUpdate:
    """Only the GUI thread can commit a verified package for installation."""
    def __init__(self, controller):
        self.controller = controller
        self.view = controller.view
        self.events = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.timer = QTimer(self.view)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)
        self.ready = self.handoff = None
        self.pending = None
        # The normal installer build sets this from installed_dir(). Keeping a
        # true default preserves the isolated worker tests and source callers.
        self.installable = True
        self.active = self.staged = self.slow = False
        self.started = None
        self.progress = ""

    def start(self):
        if self.controller.offline or not self.view.options["auto_program_update"] or self.started is not None:
            return
        self.started = time.monotonic()
        self.active = True
        self.timer.start()
        threading.Thread(target=self._fetch, daemon=True, name="program-update").start()

    def _fetch(self):
        directory = self.controller.directory
        try:
            updater.append_log(directory, "startup")
            release = updater.check_latest(self.cancel)
            if not release.newer:
                updater.append_log(directory, "current")
                self.events.put(("done", ""))
                return
            updater.append_log(directory, "found", release.number)
            path = updater.cached_setup(release, self.cancel)
            if path:
                # A complete, revalidated download from an earlier launch can
                # use the same confirmation flow as a fresh download.
                updater.append_log(directory, "cached", release.number)
                self.events.put(("ready", (path, release)))
                return
            last = -1

            def progress(done, size):
                nonlocal last
                percent = done * 100 // size
                if percent != last:
                    self.events.put(("progress", f"新版预下载中  {percent}%"))
                    last = percent

            path = updater.download(release, self.cancel, progress)
            updater.append_log(directory, "verified", release.number)
            # A freshly downloaded setup is ready for the same in-app
            # confirmation as a cached one.  The user must explicitly agree
            # before the assistant exits and starts the installer.
            self.events.put(("ready", (path, release)))
        except Exception:
            # A failed remote check must always release the manual update action.
            updater.append_log(directory, "cancel" if self.cancel.is_set() else "failed")
            self.events.put(("done", "未能更新，继续使用当前版"))

    def _show(self, text):
        self.view.program_status.setText(text)
        self.view.program_status.setVisible(bool(text))

    def _show_action(self, number):
        show = getattr(self.view, "show_program_update", None)
        if callable(show):
            show(number)

    def _hide_action(self):
        hide = getattr(self.view, "hide_program_update", None)
        if callable(hide):
            hide()

    def stop(self):
        self.timer.stop()
        self.cancel.set()
        self.active = False
        self.ready = None

    def stage(self, number, *, deferred=False, pending=None):
        if pending is not None:
            self.pending = pending
        elif self.ready is not None:
            self.pending = self.ready
        self.staged = True
        self.stop()
        updater.append_log(self.controller.directory, "deferred" if deferred else "staged", number)
        self._show(f"新版 {number} 已就绪，可在帮助与更新中立即更新")
        self._show_action(number)

    def install_pending(self):
        """Hand the retained update to the normal exit-and-install path."""
        if not self.installable or not self.pending or updater._game_running():
            return False
        path, release = self.pending
        self.handoff = (path, release, self.view.isMinimized() or not self.view.isVisible())
        self._hide_action()
        self._show("正在更新…")
        self.pending = None
        self.stop()
        self.view.quit_app()
        return True

    def _confirm_install(self, release):
        """Ask visibly from the Qt thread and never expose the cached path."""
        # A minimized startup is common when the assistant is launched with
        # the game. Restore it for this explicit update decision so the user
        # cannot miss the choice behind the game or taskbar.
        if self.view.isMinimized() or not self.view.isVisible():
            self.view.showNormal()
            self.view.raise_()
            self.view.activateWindow()
        box = QMessageBox(self.view)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("海克斯助手 · 发现新版本")
        box.setText(f"发现海克斯助手新版 {release.number}")
        box.setInformativeText(
            "立即更新会自动完成安装，设置、缓存和收藏都会保留。\n"
            "如果正在游戏，请选择下次安装。")
        install = box.addButton("立即更新", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("下次更新", QMessageBox.ButtonRole.RejectRole)
        install.setDefault(True)
        box.exec()
        return box.clickedButton() is install

    def startup_check(self):
        # Give a previously staged update priority over the daily data refresh.
        return self.active and not self.progress and time.monotonic() - self.started < STARTUP_WINDOW

    def poll(self):
        if not self.active:
            return
        if (self.controller.stop.is_set() or self.view.quitting
                or not self.view.options["auto_program_update"]):
            self.stop()
            self._show("")
            return
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "done":
                self.stop()
                self._show(value)
                return
            if kind == "ready":
                self.ready = value
            else:
                self.progress = value
        if not self.ready:
            if not self.slow and time.monotonic() - self.started >= STARTUP_WINDOW:
                self.slow = True
                updater.append_log(self.controller.directory, "background")
            self._show(self.progress or ("正在后台检查新版" if self.slow else ""))
            return
        # A slow connection or a busy session must never cause the assistant
        # to quit in the middle of a game.  The verified file is retained and
        # will be offered again on the next launch.
        if updater._game_running():
            self.stage(self.ready[1].number, deferred=True, pending=self.ready)
            return
        if not self.installable:
            # Portable or otherwise unrecognised launches still get a visible
            # update notice. They must use the Help & Updates dialog for the
            # verified installer instead of handing an invalid path to Inno.
            self.stage(self.ready[1].number, pending=self.ready)
            return
        # Other assistant dialogs should finish before opening the update
        # choice. Keep the verified download pending instead of discarding it.
        if QApplication.activeModalWidget() or QApplication.activePopupWidget():
            return
        path, release = self.ready
        self._show(f"发现新版 {release.number}，请选择立即更新或下次更新")
        if not self._confirm_install(release):
            self.ready = None
            self.staged = True
            self.stop()
            updater.append_log(self.controller.directory, "declined", release.number)
            self.pending = (path, release)
            self._show(f"新版 {release.number} 已就绪，可在帮助与更新中立即更新")
            self._show_action(release.number)
            return
        self.handoff = (path, release, self.view.isMinimized() or not self.view.isVisible())
        self._show("正在重启助手安装…")
        self.stop()
        self.view.quit_app()
