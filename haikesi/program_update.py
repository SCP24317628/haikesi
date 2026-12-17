"""One asynchronous stable-release check per installed application launch."""
from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from . import updater


def idle(controller):
    # Both the poller and the UI must have moved past champ select. Do not
    # interrupt a queue, stale observations, or the separate 101 data refresh.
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
                # Only a complete, revalidated download from an earlier launch
                # can enter the install branch. Never promote a fresh download.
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

            updater.download(release, self.cancel, progress)
            updater.append_log(directory, "verified", release.number)
            self.events.put(("staged", release.number))
        except Exception:
            # A failed remote check must always release the manual update action.
            updater.append_log(directory, "cancel" if self.cancel.is_set() else "failed")
            self.events.put(("done", "未能更新，继续使用当前版"))

    def _show(self, text):
        self.view.program_status.setText(text)
        self.view.program_status.setVisible(bool(text))

    def stop(self):
        self.timer.stop()
        self.cancel.set()
        self.active = False
        self.ready = None

    def stage(self, number, *, deferred=False):
        self.staged = True
        self.stop()
        updater.append_log(self.controller.directory, "deferred" if deferred else "staged", number)
        self._show("新版已就绪，下次启动安装")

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
            if kind == "staged":
                self.stage(value)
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
        # A slow connection or a busy startup must never cause the assistant
        # to quit in the middle of this session, even after a game ends.
        if (not self.startup_check() or QApplication.activeModalWidget()
                or QApplication.activePopupWidget() or updater._game_running()):
            self.stage(self.ready[1].number, deferred=True)
            return
        if self.controller.observed_state is None:
            return
        if not idle(self.controller):
            self.stage(self.ready[1].number, deferred=True)
            return
        self.handoff = (*self.ready, self.view.isMinimized() or not self.view.isVisible())
        self.stop()
        self.view.quit_app()
