"""Coordinate local state, guarded OCR, Tencent updates and owned shop files."""
from __future__ import annotations

import concurrent.futures
import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal, QTimer
from PySide6.QtWidgets import QApplication

from .app import CardOverlay, DetailOverlay, HotkeyFilter
from .builds import BuildWriter
from .data import UPDATE_BUDGET
from .game import GameClient, GameState, LiveHeroResolver, IN_GAME_PHASES
from .companion import Companion
from .feedback import save_titles
from .maintenance import MaintenanceDialog
from .recognition import RecognitionEngine, FrameContext, ResultGate, VisualGuard
from .recommendation import recommend
from .shop_overlay import ShopOverlay
from .vision import capture, window as win
from .vision.shop import ShopDetector
from .vision.wgc import WindowCapture, borderless_status
from .capture_status import (Win32Probe, CaptureStatus, CapturedFrame as VerifiedFrame,
                             evaluate_target, validate_frame, failure_status)


SHOP_PHASES = {"ChampSelect", *IN_GAME_PHASES}
SHOP_OPEN = object()  # Inference returns an offer, an open shop, or no panel.


def cleanup_phase(state):
    # A positive identification of another queue is safe before game launch.
    # Missing queue information during matchmaking is not evidence of a change.
    return (not state.in_game and (state.phase not in SHOP_PHASES or
            (state.phase == "ChampSelect" and state.connected and state.queue_id is not None and not state.is_hex)))


def shop_target(state, manual_pick):
    """Only an identified match can own shop files. A saved preference is not a pick."""
    if not (state.connected and state.is_hex and state.phase in SHOP_PHASES and state.game_root):
        return None
    hero = state.hero_id
    if not hero and manual_pick and manual_pick[:2] == (state.game_root, state.game_id):
        hero = manual_pick[2]
    return (state.game_root, state.game_id, hero) if hero else None


class Events(QObject):
    game = Signal(object)
    offer = Signal(object)
    shop_open = Signal(object)
    hidden = Signal(object)
    error = Signal(str)
    updated = Signal(object)
    progress = Signal(object)
    builds = Signal(object)
    capture_status = Signal(object)
    feedback = Signal(str)


def present_offer(cards, store, hero_id, offer, revoked, rect, companion=None):
    """Keep confirmed positions stable. A changing column never shows an old score."""
    ids = [None if offer.group_changed or pending or (i < len(revoked) and revoked[i]) else aid
           for i, (aid, pending) in enumerate(zip(offer.slots, offer.pending_columns))]
    rows = recommend(store, hero_id, ids)
    if companion:
        companion.advise(rows, hero_id, ids)
    timed_out = getattr(offer, "timed_out", ())
    icons = getattr(offer, "icon_columns", ())
    for i, card in enumerate(cards):
        box = offer.boxes[i] if i < len(offer.boxes) else None
        if (i >= len(rows) or not box or not (rect.left <= box[0] < box[2] <= rect.right
                                              and rect.top <= box[1] < box[3] <= rect.bottom)):
            card.hide()
        elif ids[i]:
            if i < len(icons) and icons[i]:
                rows[i]["icon"] = True
            card.present(rows[i], box, rect)
        elif i < len(timed_out) and timed_out[i]:
            card.present({"pending": True, "preferred": False, "id": None, "timed_out": True}, box, rect)
        elif (offer.group_changed or offer.pending_columns[i]
              or (offer.slots[i] is None and offer.matched() >= 2)):
            card.present({"pending": True, "preferred": False, "id": None}, box, rect)
        else:
            card.hide()


class VisionLoop:
    """Capture and invalidate independently while the inference thread is busy."""
    def __init__(self, events, store, resources, directory):
        self.events, self.store, self.resources, self.directory = events, store, resources, directory
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.context = None
        self.engine = None
        self.engine_identity = None
        self.dictionary_sha = None
        self.revision = 0
        self.latest_event = None
        self.latest_capture_event = None
        self.capture_fingerprint = None
        self.feedback_request = None
        self.probe = Win32Probe()
        self.thread = threading.Thread(target=self.run, daemon=True, name="local-capture")
        self.thread.start()

    def configure(self, context):
        with self.lock:
            before = self.context.identity() if self.context else None
            after = context.identity() if context else None
            if before != after:
                self.feedback_request = None
                self.revision += 1
                self.latest_event = (after, self.revision)
                self.latest_capture_event = (after, self.revision)
                self.capture_fingerprint = None
            self.context = context

    def request_feedback(self, ctx):
        with self.lock:
            self.feedback_request = (ctx.identity(), time.monotonic())

    def feedback(self, frame, ctx, offer, revoked):
        with self.lock:
            request = getattr(self, "feedback_request", None)
            if not request or request[0] != ctx.identity():
                return
            if ctx.captured_at < request[1]:
                return
            self.feedback_request = None
        saved = False
        try:
            if (time.monotonic() - request[1] < 2 and win.is_foreground(ctx.hwnd)
                    and not any(revoked) and offer is not SHOP_OPEN):
                saved = save_titles(self.directory, frame, ctx.geometry[:2], offer)
        except Exception:
            self.events.feedback.emit("标题反馈保存失败，请检查本地数据目录。")
            return
        self.events.feedback.emit("已保存候选标题和识别结果到本机 feedback 文件夹。" if saved
                                  else "未找到稳定的候选标题，未保存图片。")

    def publish(self, signal, context, payload):
        """Publish only for the active capture epoch; GUI checks this authority."""
        identity = context.identity() if context else None
        with self.lock:
            current = self.context.identity() if self.context else None
            if identity != current:
                return
            self.revision += 1
            self.latest_event = (identity, self.revision)
            packet = (identity, self.revision, payload)
        signal.emit(packet)

    def current_event(self, identity, revision):
        with self.lock:
            return self.latest_event == (identity, revision)

    def publish_capture_status(self, context, status):
        identity = context.identity() if context else None
        with self.lock:
            current = self.context.identity() if self.context else None
            if identity != current:
                return
            fingerprint = (identity, status.code, status.message, status.warnings)
            if fingerprint == self.capture_fingerprint:
                return
            self.capture_fingerprint = fingerprint
            self.revision += 1
            self.latest_capture_event = (identity, self.revision)
            packet = (identity, self.revision, status)
        self.events.capture_status.emit(packet)

    def current_capture_event(self, identity, revision):
        with self.lock:
            return self.latest_capture_event == (identity, revision)

    def refresh_dictionary(self):
        # The inference thread owns the detector; invalidate publication immediately.
        with self.lock:
            self.revision += 1
            self.latest_event = (self.context.identity() if self.context else None, self.revision)

    def infer(self, frame, ctx):
        sha = (self.store.metadata("augments").get("sha256"), self.store.metadata("heroes").get("sha256"),
               getattr(self.store, "title_revision", 0))
        if self.engine is None or sha != self.dictionary_sha:
            self.engine = RecognitionEngine(self.store.augments(), self.resources / "models", self.directory)
            self.dictionary_sha = sha
            self.engine_identity = None
        if ctx.identity() != self.engine_identity:
            self.engine.reset(hero_id=ctx.hero_id,
                              recalibrate=self.engine_identity is not None and ctx.geometry != self.engine_identity[2])
            self.engine_identity = ctx.identity()
            self.shop_detector = ShopDetector()
            self.in_shop = False
        # The shop and augment cards share the same validated frame and OCR
        # worker. Never infer that the shop opened just because P was pressed.
        if ctx.hero_id and self.shop_detector.scan(frame, self.engine.detector.ocr):
            if not self.in_shop:
                self.engine.reset(hero_id=ctx.hero_id)
            self.in_shop = True
            return SHOP_OPEN
        self.in_shop = False
        return self.engine.scan(frame, (ctx.geometry[0], ctx.geometry[1]))

    def run(self):
        guard, gate = VisualGuard(), ResultGate()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-ocr")
        future, source, last_identity = None, None, None
        failures, retry_at = 0, 0.0
        session, last_sequence = None, None
        missing_since = None
        shop_visible = False

        def invalidate():
            nonlocal source, missing_since, shop_visible
            # Keep the worker slot until completion, but a gap in valid frames
            # invalidates its result even if the game returns with the same HWND.
            source = None
            missing_since = None
            shop_visible = False
            guard.clear()
            gate.clear()

        def close_session():
            nonlocal session, last_sequence
            invalidate()
            current, session = session, None
            last_sequence = None
            if current is not None:
                try:
                    current.close()
                except Exception:
                    pass  # No secondary backend or other HWND is ever selected.

        try:
            while not self.stop.is_set():
                started = time.monotonic()
                with self.lock:
                    supplied = self.context
                active = supplied and win.is_foreground(supplied.hwnd)
                if not active:
                    close_session()
                    if last_identity is not None:
                        self.publish(self.events.hidden, supplied, None)
                    self.publish_capture_status(supplied, CaptureStatus("TARGET_BACKGROUND", False,
                                                "游戏不在前台，窗口采集已停止；返回游戏后重新建立采集。"))
                    last_identity = None
                    self.stop.wait(.1)
                    continue
                ctx = supplied
                if ctx.identity() != last_identity:
                    close_session()
                    self.publish(self.events.hidden, ctx, None)
                    last_identity = ctx.identity()
                    retry_at = 0
                if time.monotonic() < retry_at:
                    self.stop.wait(.1)
                    continue
                target = None
                stage = "capture"
                try:
                    # A client HWND cannot establish a game mode or a card offer.
                    companions = tuple(getattr(win, "_companions", ()))
                    target = self.probe.inspect(supplied.hwnd, companions=companions)
                    checked = evaluate_target(target, kind="game", backend="wgc")
                    if not checked.allowed or target.rect != supplied.geometry:
                        close_session()
                        self.publish(self.events.hidden, ctx, None)
                        if checked.allowed:
                            checked = CaptureStatus("TARGET_GEOMETRY_CHANGED", False,
                                                    "窗口位置或缩放已改变，等待重新定位后继续采集。", target)
                        self.publish_capture_status(ctx, checked)
                        self.stop.wait(.1)
                        continue
                    if session is None:
                        # 400 ms freshness + 100 ms polling prevents stale cards
                        # remaining visible beyond 500 ms after the last frame.
                        session = WindowCapture(supplied.hwnd, max_age=.4)
                    captured = session.get()
                    if captured is None:
                        invalidate()
                        self.publish(self.events.hidden, ctx, None)
                        self.publish_capture_status(ctx, CaptureStatus("CAPTURE_WAITING_FRAMES", False,
                                                    "窗口采集未返回有效新画面，推荐已隐藏；不会改抓桌面。", target,
                                                    checked.warnings))
                        self.stop.wait(.1)
                        continue
                    after = self.probe.inspect(supplied.hwnd, companions=companions)
                    rect = captured.rect
                    geometry = (rect.left, rect.top, rect.width, rect.height)
                    proof = VerifiedFrame(captured.image, supplied.hwnd, target.process.pid, geometry, "wgc",
                                          captured.captured_at, True, target.process.started)
                    checked = validate_frame(proof, target, after, max_age=.4)
                    if not checked.allowed:
                        close_session()
                        self.publish(self.events.hidden, ctx, None)
                        self.publish_capture_status(ctx, checked)
                        self.stop.wait(.1)
                        continue
                    frame = captured.image
                    ctx = replace(supplied, captured_at=captured.captured_at)
                    origin = (rect.left, rect.top)
                    gate.set_context(ctx)
                    if capture.is_blank(frame):
                        invalidate()
                        self.publish(self.events.hidden, ctx, None)
                        self.publish_capture_status(ctx, CaptureStatus("CAPTURE_EMPTY_FRAME", False,
                                                    "当前游戏画面为空，已暂时隐藏推荐。若持续出现，可尝试切换为无边框或窗口化模式。", target))
                        self.stop.wait(.1)
                        continue
                    self.publish_capture_status(ctx, checked)
                    stage = "ocr"
                    prior_revoked = guard.revoked
                    revoked = guard.changed(frame, origin, now=ctx.captured_at) if guard.boxes else ()
                    # Pending identities were already masked in the offer. Re-hiding
                    # the same HWND on every frame would flicker until confirmation.
                    if any(now and not prior for now, prior in zip(revoked, prior_revoked)):
                        self.publish(self.events.hidden, ctx, revoked)
                    if future is not None and source is None and future.done():
                        future = None
                        self.engine_identity = None  # force re-confirmation on the next frame
                    if future is not None and source is not None and future.done():
                        completed = future
                        source_frame, source_ctx = source
                        future, source = None, None
                        offer = completed.result()
                        if gate.accept(source_ctx):
                            if getattr(self, "feedback_request", None):
                                self.feedback(source_frame, source_ctx, offer, ())
                            if offer is SHOP_OPEN:
                                guard.clear()
                                missing_since = None
                                self.publish(self.events.shop_open, source_ctx, source_ctx)
                            elif offer is None:
                                if shop_visible:
                                    self.publish(self.events.hidden, ctx, None)
                                if missing_since is None:
                                    missing_since = source_ctx.captured_at
                            else:
                                # offer.at is the original OCR time, including for
                                # cached results (rechecked every 5 s). Freshness
                                # comes from ResultGate + the current pixel guard.
                                missing_since = None
                                guard.arm(source_frame, offer, origin)
                                revoked = guard.changed(frame, origin, now=ctx.captured_at)
                                self.publish(self.events.offer, source_ctx, (source_ctx, offer, revoked))
                            shop_visible = offer is SHOP_OPEN
                    # Bridge an isolated OCR miss, but never keep an old group
                    # indefinitely. This also expires while the next OCR is busy;
                    # visual revocation and capture failures still hide sooner.
                    if guard.boxes and missing_since is not None and time.monotonic() - missing_since >= .35:
                        guard.clear()
                        self.publish(self.events.hidden, ctx, None)
                    sequence = (captured.generation, captured.sequence)
                    if future is None and sequence != last_sequence:
                        source = (frame, ctx)
                        future = pool.submit(self.infer, frame, ctx)
                        last_sequence = sequence
                    failures = 0
                except Exception as exc:
                    close_session()
                    self.publish(self.events.hidden, ctx, None)
                    if stage == "capture":
                        status = failure_status(target, exc)
                        messages = {
                            "ITEM_UNAVAILABLE": "Windows 无法创建目标窗口捕获对象；请确认游戏和助手位于同一桌面会话，并检查权限级别。不会改抓桌面。",
                            "TARGET_CLOSED": "目标窗口捕获会话已结束，等待游戏窗口恢复。",
                            "TARGET_HIDDEN": "目标窗口已隐藏或最小化，窗口采集已停止。",
                            "TARGET_CHANGED": "目标窗口所属进程已改变，已停止采集并等待重新绑定。",
                            "GEOMETRY_UNAVAILABLE": "无法定位游戏窗口。请先切回游戏，若仍无推荐，可尝试无边框或窗口化模式。",
                            "GEOMETRY_MISMATCH": "捕获尺寸与游戏客户区不一致，等待窗口稳定后重试。",
                            "STALE_FRAME": "窗口采集没有新的有效画面，旧推荐已隐藏。",
                            "EMPTY_SURFACE": "Windows 返回空白捕获表面，尚未获得游戏画面。",
                            "INVALID_TARGET": "无法确认目标属于已验证的英雄联盟安装，已停止采集。",
                        }
                        backend_code = getattr(exc, "code", None)
                        if backend_code in messages:
                            status = replace(status, code="WGC_" + backend_code, message=messages[backend_code])
                        if target:
                            status = replace(status, warnings=evaluate_target(target, kind="game", backend="wgc").warnings)
                        if (status.code == "CAPTURE_ACCESS_DENIED" and target and
                                target.own_process.integrity is not None and target.own_process.integrity <= 0x1000):
                            status = replace(status, message=(
                                "Windows 拒绝采集，助手在低完整性环境中运行。请退出助手，将 Haikesi.exe 保存到 "
                                r"%LOCALAPPDATA%\Programs\Haikesi 后重新打开。"
                            ), warnings=())
                    else:
                        status = CaptureStatus("OCR_UNAVAILABLE", False,
                                               f"已获取窗口画面，但本地识别暂不可用（{type(exc).__name__}）；请检查模型或重启助手。", target)
                    self.publish_capture_status(ctx, status)
                    # Keep a running inference: dropping its handle would enqueue
                    # unbounded work when capture repeatedly fails.
                    if future is None or future.done():
                        future = None
                        self.engine_identity = None
                    failures += 1
                    retry_at = time.monotonic() + min(5, 2 ** min(failures - 1, 3))
                self.stop.wait(max(.02, getattr(self, "interval", .1) - (time.monotonic() - started)))
        finally:
            close_session()
            pool.shutdown(wait=False, cancel_futures=True)


class Controller(QObject):
    def __init__(self, view, store, settings, resources, directory, *, offline=False):
        super().__init__(view)
        self.view, self.store, self.settings = view, store, settings
        self.view.controller = self
        self.overlays_hidden = False
        self.resources, self.directory = resources, directory
        self.offline = offline
        self.events = Events()
        self.state = GameState()
        self.active_hero = None
        self.manual_hero = settings.get("manual_hero") or None
        self.paused = bool(settings.get("paused"))
        self.cancel_update = threading.Event()
        self.stop = threading.Event()
        self.updating = False
        self.update_deadline = None
        self.pending_update = False
        self.last_build_key = None
        self.build_recheck_at = 0.0
        self.manual_shop_pick = None
        self.cleanup_pending = False
        self.late_shop_write = False
        self.last_root = None
        self.builds_busy = False
        self.build_retry_at = 0.0
        self.build_failures = 0
        self.build_operation = 0
        self.state_lock = threading.RLock()
        self.observed_state = None
        self.epoch = 0
        self.current_context = None
        self.capture_diagnostic = None
        self.last_offer_time = 0.0
        self.last_shop_time = 0.0
        self.last_game_identity = None
        self.was_in_game = False
        self.startup_cleaned = False
        self.checked_startup = False
        self.build_writer = BuildWriter(directory / "builds")
        self.cards = [CardOverlay(i) for i in range(4)]
        self.shop_overlay = ShopOverlay()
        self.detail = DetailOverlay()
        win.add_companion(int(self.detail.winId()))
        self.hotkey = HotkeyFilter(self.toggle_details)
        self.visibility_key = HotkeyFilter(self.toggle_overlays, 0x484C, 3)
        self.feedback_key = HotkeyFilter(self.save_feedback, 0x484D, 3)
        for key in (self.hotkey, self.visibility_key, self.feedback_key):
            QApplication.instance().installNativeEventFilter(key)
        view.setup_tray(self)
        self.companion = Companion(self)
        view.maintenance.clicked.connect(self.maintenance)
        self.vision = VisionLoop(self.events, store, resources, directory)
        self.apply_settings()
        self.events.game.connect(self.on_game)
        self.events.game.connect(self.companion.observe)
        self.events.feedback.connect(self.notice)
        self.events.offer.connect(self.on_offer)
        self.events.shop_open.connect(self.on_shop_open)
        self.events.hidden.connect(self.on_hidden)
        self.events.capture_status.connect(self.on_capture_status)
        self.events.error.connect(lambda message: view.status_detail.setText(message))
        self.events.progress.connect(self.on_progress)
        self.events.updated.connect(self.on_updated)
        self.events.builds.connect(self.on_builds)
        view.hero_changed.connect(self.select_hero)
        view.pause_requested.connect(self.toggle_pause)
        view.update_requested.connect(lambda: self.start_update(manual=True))
        view.settings_changed.connect(self.apply_settings)
        view.manual_mode_changed.connect(self.manual_mode)
        view.closing.connect(self.shutdown)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(100)
        self.poll_thread = threading.Thread(target=self.poll_game, daemon=True, name="local-game-state")
        self.poll_thread.start()
        self.select_hero(self.manual_hero, user_pick=False)
        self.view.pause.setText("继续识别" if self.paused else "暂停识别")

    def apply_settings(self):
        opts = self.view.options
        self.vision.interval = (.16, .10, .07)[opts["speed"]]
        for card in self.cards:
            card.options = opts
            card.setWindowOpacity(opts["opacity"] / 100)
            card._presented_rect = None
            card.update()
        self.companion.history()
        failed = [name for key, name in ((self.visibility_key, "F8"), (self.feedback_key, "F9"))
                  if not key.register(name)]
        self.view.hotkey_hint.setToolTip("Ctrl+Alt+" + " / ".join(failed) + " 被占用" if failed else
                                       "Ctrl+Alt+F8 显隐提示　Ctrl+Alt+F9 本地标题反馈")
        if not self.hotkey.register(self.settings.get("hotkey")):
            self.view.hotkey_hint.setText(f'{self.settings.get("hotkey")} 不可用，请在设置中更换')
        else:
            self.view.hotkey_hint.setText(self.view.shortcut_text())

    def notice(self, message):
        self.view.footer.setText(message)
        if self.view.tray and not self.current_context:
            self.view.tray.showMessage("海克斯助手", message)

    def toggle_overlays(self):
        self.overlays_hidden = not self.overlays_hidden
        self.epoch += 1
        self.hide_cards()
        self.detail.hide()
        self.tick()
        self.show_status()

    def save_feedback(self):
        if self.current_context and self.last_offer_time and win.is_foreground(self.current_context.hwnd):
            self.vision.request_feedback(self.current_context)
        else:
            self.notice("未识别到前台游戏候选，未保存图片。")

    def maintenance(self):
        def busy():
            return bool(self.state.phase in SHOP_PHASES or self.state.in_game or self.updating
                        or self.builds_busy or win.find_game_window())
        dialog = MaintenanceDialog(self.view, self.store, self.directory, self.settings, busy,
                                   self.view.quit_app, offline=self.offline)
        dialog.exec()
        dialog.deleteLater()

    def poll_game(self):
        client, previous_path = None, None
        while not self.stop.is_set():
            path = self.settings.get("game_root")
            if client is None or path != previous_path:
                if client is not None:
                    client.close()
                client = GameClient(Path(path) if path else None)
                resolver = LiveHeroResolver()
                previous_path = path
            try:
                observed = client.poll()
                if observed.in_game:
                    self.cancel_update.set()
                observed = resolver.resolve(observed, win.find_game_window(), self.store.heroes())
                with self.state_lock:
                    self.observed_state = observed
                self.events.game.emit(observed)
            except Exception:
                self.events.error.emit("游戏状态读取失败，等待重新连接。")
            # Catch last-second hero swaps before the game reads its item sets.
            self.stop.wait(.4 if self.observed_state and self.observed_state.phase == "ChampSelect" else 1)
        if client is not None:
            client.close()

    def effective_hex(self):
        if self.state.connected and self.state.queue_id is not None:
            return self.state.is_hex
        return self.state.is_hex or bool(self.settings.get("manual_mode"))

    def session_id(self):
        return f"{self.state.game_id or 'local'}:{self.epoch}"

    def on_game(self, state):
        with self.state_lock:
            if self.observed_state is not None and state is not self.observed_state:
                # Ignore a queued older phase if the polling thread already has
                # a newer one; stale Lobby events must not resume downloads.
                return
            previous = self.state
            self.state = state
        changed_match = (previous.game_id, previous.game_root) != (state.game_id, state.game_root)
        if changed_match or state.phase not in SHOP_PHASES or state.hero_id:
            self.manual_shop_pick = None
        if (changed_match or state.phase != previous.phase or state.hero_id != previous.hero_id
                or state.is_hex != previous.is_hex):
            # Read back on loading and reconnect as well. Matching files are not rewritten.
            self.last_build_key = None
            self.build_retry_at = 0
            self.build_failures = 0
            if changed_match or state.phase == "ChampSelect":
                self.late_shop_write = False
            if state.phase in SHOP_PHASES and state.is_hex:
                self.view.shop.setText("商店配装 · 正在核对" if state.hero_id else "商店配装 · 等待本局英雄")
            elif state.phase in SHOP_PHASES:
                self.view.shop.setText("商店配装 · 仅支持海克斯大乱斗")
        game_identity = (state.game_id, state.in_game, state.phase == "ChampSelect")
        if self.last_game_identity != game_identity:
            self.epoch += 1
            self.hide_cards()
            self.capture_diagnostic = None
            self.last_game_identity = game_identity
        hero_id = state.hero_id or self.manual_hero
        if hero_id != self.active_hero:
            self.active_hero = hero_id
            self.epoch += 1
            self.hide_cards()
            self.view.set_hero(hero_id)
        teams = [self.store.heroes().get(h, {}).get("name", h) for h in state.team_ids]
        fallback = "本局未提供队友信息" if state.in_game else "等待选人" if state.connected else "等待客户端"
        self.view.team.setText(" / ".join(teams) or fallback)
        if state.game_root:
            self.last_root = state.game_root
        if state.phase == "ChampSelect" and state.is_hex:
            # A dodge can return directly to the lobby without a game window.
            # An intermediate disconnect must not erase the just-prepared sets.
            self.startup_cleaned = False
        if state.in_game or win.find_game_window():
            self.cancel_update.set()
            self.was_in_game = True
        elif self.was_in_game and state.phase not in ("Reconnect", "GameStart") and (
                state.connected or state.phase == "Disconnected"):
            self.was_in_game = False
            self.startup_cleaned = True
            self.epoch += 1
            self.last_build_key = None
            self.submit_cleanup()
        elif state.connected and state.game_root and cleanup_phase(state) and not self.startup_cleaned:
            self.startup_cleaned = True
            self.submit_cleanup()
        if state.phase in SHOP_PHASES and state.is_hex:
            self.cleanup_pending = False
            self.prepare_builds()
        if not self.checked_startup:
            self.checked_startup = True
            if self.settings.get("auto_update") and self.store.due():
                self.start_update()
        elif self.pending_update and not self.updating and not state.in_game and not win.find_game_window():
            self.start_update()
        self.show_status()

    def show_status(self):
        s = self.state
        diagnostic = self.capture_diagnostic
        active = self.current_context is not None or (s.in_game and self.effective_hex())
        if self.paused:
            message = "识别已暂停"
        elif getattr(self, "overlays_hidden", False):
            message = "局内提示已隐藏 · Ctrl+Alt+F8 恢复"
        elif active and diagnostic and not diagnostic.allowed and diagnostic.code != "TARGET_BACKGROUND":
            message = "窗口采集 / 识别暂不可用"
        elif active and not self.current_context:
            message = "等待游戏窗口回到前台"
        elif active and not (diagnostic and diagnostic.allowed):
            message = "正在等待游戏画面"
        elif active:
            message = "海克斯大乱斗 · 正在本地识别"
        elif s.phase == "ChampSelect" and s.is_hex:
            message = "选人阶段 · 已同步腾讯数据"
        elif s.connected:
            message = "等待海克斯大乱斗" if not s.is_hex else "已连接英雄联盟"
        else:
            message = "等待英雄联盟客户端"
        phases = {"None": "客户端大厅", "Lobby": "游戏房间", "Matchmaking": "匹配中", "ReadyCheck": "确认对局",
                  "ChampSelect": "选择英雄", "GameStart": "游戏加载", "InProgress": "对局中", "Reconnect": "等待重连",
                  "WaitingForStats": "正在结算", "EndOfGame": "对局结束", "Disconnected": "等待客户端"}
        detail = s.error or f"{phases.get(s.phase, '客户端已连接')}。按 P 打开商店查看推荐出装。{self.settings.get('hotkey')} 查看英雄优选与加点。"
        if s.connected and s.queue_id is not None and not s.is_hex:
            detail = "当前模式不在海克斯大乱斗支持范围，自动识别和配装已停用。"
        if diagnostic and active and not self.paused:
            if not diagnostic.allowed and diagnostic.code != "TARGET_BACKGROUND":
                detail = diagnostic.message
            elif diagnostic.allowed and self.current_context:
                detail = "已验证目标窗口画面 · " + detail
            elif diagnostic.code == "TARGET_BACKGROUND":
                detail = diagnostic.message + " · " + detail
            if diagnostic.warnings:
                detail += "\n" + "\n".join(diagnostic.warnings)
            if diagnostic.allowed and borderless_status() in ("denied_by_system", "denied_by_user", "not_declared"):
                detail += "\nWindows 未允许无边框采集，游戏边缘可能显示黄色提示。"
        self.view.status.setText(message)
        self.view.status_detail.setText(detail)

    def on_capture_status(self, packet):
        identity, revision, status = packet
        current_identity = self.current_context.identity() if self.current_context else None
        if identity != current_identity or not self.vision.current_capture_event(identity, revision):
            return
        previous = self.capture_diagnostic
        # Pausing is not evidence that an access or OCR failure recovered.
        if (status.code == "TARGET_BACKGROUND" and previous is not None and
                not previous.allowed and previous.code != "TARGET_BACKGROUND"):
            return
        self.capture_diagnostic = status
        if not status.allowed:
            self.hide_cards()
        self.show_status()

    def select_hero(self, hero_id, *, user_pick=True):
        self.manual_hero = hero_id if hero_id in self.store.heroes() else None
        if user_pick:
            s = self.state
            self.manual_shop_pick = ((s.game_root, s.game_id, self.manual_hero)
                                     if s.phase in SHOP_PHASES and s.is_hex and not s.hero_id and self.manual_hero else None)
        if self.settings.get("manual_hero") != (self.manual_hero or ""):
            self.settings.set("manual_hero", self.manual_hero or "")
        selected = self.state.hero_id or self.manual_hero
        if selected != self.active_hero:
            self.active_hero = selected
            self.epoch += 1
            self.hide_cards()
        self.view.set_hero(selected)
        if self.state.phase in SHOP_PHASES and self.state.is_hex:
            self.build_retry_at = 0
            self.prepare_builds()

    def manual_mode(self, value):
        self.settings.set("manual_mode", bool(value))
        self.epoch += 1
        self.hide_cards()

    def toggle_pause(self):
        self.paused = not self.paused
        self.settings.set("paused", self.paused)
        self.epoch += 1
        self.hide_cards()
        self.detail.hide()
        self.view.pause.setText("继续识别" if self.paused else "暂停识别")
        self.show_status()

    def tick(self):
        if self.updating and self.update_deadline and time.monotonic() >= self.update_deadline + 1:
            # Keep the button usable even if a local filesystem operation stalls.
            self.cancel_update.set()
            self.cancel_update = threading.Event()
            self.on_updated({"timed_out": True})
        hwnd = win.find_game_window()
        rect = win.client_rect(hwnd) if hwnd else None
        foreground = hwnd and win.is_foreground(hwnd)
        allowed = (not self.paused and not getattr(self, "overlays_hidden", False)
                   and self.effective_hex() and foreground and rect)
        if hwnd:
            self.cancel_update.set()
        if not allowed:
            if self.current_context is not None:
                # Background/resume is a new recognition epoch even with the same HWND.
                self.epoch += 1
                self.current_context = None
                if self.capture_diagnostic and self.capture_diagnostic.allowed:
                    self.capture_diagnostic = None
                self.show_status()
            self.vision.configure(None)
            self.hide_cards()
            # The interactive detail panel is a companion foreground window.
            self.detail.hide()
            return
        geometry = (rect.left, rect.top, rect.width, rect.height)
        ctx = FrameContext(self.session_id(), hwnd, geometry, self.active_hero, time.monotonic())
        changed = self.current_context is None or ctx.identity() != self.current_context.identity()
        if changed and self.current_context is not None:
            self.hide_cards()
            self.detail.hide()
            self.capture_diagnostic = None
        self.current_context = ctx
        self.vision.configure(ctx)
        if changed:
            self.show_status()
        if self.last_offer_time and time.monotonic() - self.last_offer_time > 2:
            self.hide_cards()
        if self.last_shop_time and time.monotonic() - self.last_shop_time > .5:
            self.shop_overlay.hide()
            self.last_shop_time = 0.0

    def on_shop_open(self, packet):
        identity, revision, ctx = packet
        current = self.current_context
        if (not current or current.identity() != identity or not self.vision.current_event(identity, revision)
                or self.paused or not win.is_foreground(ctx.hwnd) or self.stop.is_set()):
            return
        # A saved manual preference is never evidence of this match's champion.
        target = shop_target(self.state, self.manual_shop_pick)
        rect = win.client_rect(ctx.hwnd)
        if (not target or target[2] != ctx.hero_id or ctx.hero_id != self.active_hero
                or not rect or (rect.left, rect.top, rect.width, rect.height) != ctx.geometry
                or not 0 <= time.monotonic() - ctx.captured_at <= .5):
            self.hide_cards()
            return
        if not self.last_shop_time:
            self.hide_cards()
        self.last_shop_time = ctx.captured_at
        if companion := getattr(self, "companion", None):
            self.shop_overlay.set_context(*companion.context(ctx.hero_id))
        self.shop_overlay.present(self.store, ctx.hero_id, rect)

    def on_offer(self, packet):
        identity, revision, payload = packet
        if not self.vision.current_event(identity, revision):
            return
        ctx, offer, revoked = payload
        current = self.current_context
        if (not current or current.identity() != ctx.identity() or time.monotonic() - ctx.captured_at > 2
                or ctx.hero_id != self.active_hero or not win.is_foreground(ctx.hwnd) or self.paused):
            return
        rect = win.client_rect(ctx.hwnd)
        if not rect or (rect.left, rect.top, rect.width, rect.height) != ctx.geometry:
            return
        self.shop_overlay.hide()
        self.last_shop_time = 0.0
        present_offer(self.cards, self.store, self.active_hero, offer, revoked, rect, getattr(self, "companion", None))
        self.last_offer_time = time.monotonic()

    def on_hidden(self, packet):
        identity, revision, revoked = packet
        current = self.current_context
        if (not current or current.identity() != identity or
                not self.vision.current_event(identity, revision)):
            return
        self.hide_cards(revoked)

    def hide_cards(self, revoked=None):
        if revoked is None:
            self.last_offer_time = 0.0
            self.last_shop_time = 0.0
            self.shop_overlay.hide()
            for card in self.cards:
                card.hide()
        else:
            for i, card in enumerate(self.cards):
                if i < len(revoked) and revoked[i]:
                    card.hide()
                # Partial observations never retain a preferred badge.
                card.row["preferred"] = False
                if card.row.get("skill_priority"):
                    card.row.update(skill_priority=None, message="等待完整选项")
                card.update()

    def toggle_details(self):
        if self.detail.isVisible():
            self.detail.hide()
            return
        ctx = self.current_context
        if not ctx or not win.is_foreground(ctx.hwnd):
            return
        self.companion.details()
        rect = win.client_rect(ctx.hwnd)
        if rect:
            scale = max(.8, rect.height / 1080)
            target = win.Rect(rect.left + int(24 * scale), rect.top + int(80 * scale), int(500 * scale), int(min(800 * scale, rect.height - 120 * scale)))
            win.set_window_rect(int(self.detail.winId()), target)
            self.detail.show()
            win.set_window_rect(int(self.detail.winId()), target)

    def prepare_builds(self):
        pick = self.manual_shop_pick
        target = shop_target(self.state, pick)
        with self.state_lock:
            observed = self.observed_state or self.state
        if (not target or target[2] != self.active_hero or self.builds_busy
                or target != shop_target(observed, pick) or time.monotonic() < self.build_retry_at):
            return
        root, game_id, _ = target
        hero = self.store.heroes().get(self.active_hero)
        meta = self.store.metadata("hero_" + self.active_hero)
        key = (str(root), self.active_hero, meta.get("sha256"))
        if key == self.last_build_key and time.monotonic() < self.build_recheck_at:
            return
        self.builds_busy = True
        self.build_operation += 1
        operation = self.build_operation
        detail = self.store.hero_detail(self.active_hero) if hero else {}
        hero = hero or {"id": self.active_hero}
        def write():
            late = False
            try:
                with self.state_lock:
                    current = self.observed_state or self.state
                    valid = (not self.stop.is_set() and self.active_hero == key[1]
                             and shop_target(current, self.manual_shop_pick) == target
                             and self.store.metadata("hero_" + key[1]).get("sha256") == key[2])
                    late = current.phase in ("InProgress", "Reconnect") or bool(win.find_game_window())
                    result = self.build_writer.write(root, hero, detail) if valid else {"status": "superseded"}
            except Exception as exc:
                result = {"status": "error", "message": f"配装写入失败（{type(exc).__name__}），稍后重试"}
            self.events.builds.emit({"operation": operation, "kind": "write", "key": key, "result": result,
                                     "game_id": game_id, "late": late})
        threading.Thread(target=write, daemon=True, name="shop-config").start()

    def submit_cleanup(self):
        if not self.last_root or not cleanup_phase(self.state) or win.find_game_window():
            return
        if self.builds_busy:
            self.cleanup_pending = True
            return
        self.cleanup_pending = False
        self.builds_busy = True
        self.build_operation += 1
        operation = self.build_operation
        root = self.last_root
        def cleanup():
            try:
                with self.state_lock:
                    current = self.observed_state or self.state
                    valid = (not self.stop.is_set() and cleanup_phase(current)
                             and not win.find_game_window())
                    result = self.build_writer.cleanup(root) if valid else {"status": "superseded"}
            except Exception as exc:
                result = {"status": "error", "message": f"配装清理失败（{type(exc).__name__}）"}
            self.events.builds.emit({"operation": operation, "kind": "cleanup", "key": None, "result": result})
        threading.Thread(target=cleanup, daemon=True, name="shop-cleanup").start()

    def on_builds(self, packet):
        if packet["operation"] != self.build_operation:
            return
        self.builds_busy = False
        if self.cleanup_pending and cleanup_phase(self.state):
            self.submit_cleanup()
            return
        result = packet["result"]
        status = result.get("status")
        key = packet.get("key")
        if packet["kind"] == "write":
            current_key = (str(self.state.game_root), self.active_hero,
                           self.store.metadata("hero_" + self.active_hero).get("sha256") if self.active_hero else None)
            target = shop_target(self.state, self.manual_shop_pick)
            if (key != current_key or status == "superseded" or not target
                    or target[1] != packet.get("game_id") or target[2] != key[1]):
                self.prepare_builds()
                return
            if status in ("written", "unchanged"):
                self.last_build_key = key
                self.build_recheck_at = time.monotonic() + (3 if self.state.phase == "ChampSelect" else 15)
                if status == "written":
                    self.late_shop_write = packet["late"]
                self.build_failures = 0
                self.build_retry_at = 0
            else:
                self.build_failures += 1
                self.build_retry_at = time.monotonic() + min(30, 2 ** min(self.build_failures, 5))
        elif status == "superseded":
            self.prepare_builds()
            return
        elif status == "cleaned" and self.state.phase in SHOP_PHASES and self.state.is_hex:
            self.prepare_builds()
            return
        if status in ("written", "unchanged"):
            name = self.store.heroes().get(key[1], {}).get("name", key[1])
            hint = "局内补写 · 原生列表可能需下次加载" if self.late_shop_write else "按 P → 配装方案 → 海克斯助手"
            self.view.shop.setText(f'{name} · 已核对 {len(result.get("written", []))} 套配装文件\n{hint}')
        elif status == "cleaned":
            self.last_build_key = None
            if self.state.phase == "ChampSelect" and not self.state.is_hex:
                self.view.shop.setText("商店配装 · 仅支持海克斯大乱斗")
            else:
                self.view.shop.setText("商店配装：上局自有方案已清理" if result.get("removed") else "商店配装：等待选人")
        else:
            self.view.shop.setText("商店配装：" + result.get("message", status or "未知状态"))

    def start_update(self, manual=False):
        started = time.monotonic()
        if self.offline:
            self.view.update_status("offline", "离线模式已停用下载，正在使用本地数据。")
            return
        if self.updating:
            return
        with self.state_lock:
            current = self.observed_state or self.state
        if current.in_game or win.find_game_window():
            self.pending_update = True
            self.view.update_status("queued", "数据更新已排队，对局结束后自动继续。")
            return
        self.pending_update = False
        self.updating = True
        self.update_deadline = deadline = started + UPDATE_BUDGET
        self.cancel_update = request = threading.Event()
        priority = self.active_hero
        self.view.update_status("checking", "正在检查腾讯 101，优先更新当前英雄，最长等待 30 秒。")

        def progress(event):
            self.events.progress.emit({**event, "request": request})

        def work():
            try:
                result = self.store.update(request, progress, deadline=deadline, priority_hero=priority)
            except Exception as exc:
                result = {"complete": False, "errors": [type(exc).__name__]}
            result["request"] = request
            result["started"] = started
            self.events.updated.emit(result)
        threading.Thread(target=work, daemon=True, name="tencent-data").start()

    def on_progress(self, event):
        key, status = event["key"], event["status"]
        if not self.updating or key == "update" or event.get("request", self.cancel_update) is not self.cancel_update:
            return
        i, total = event.get("index", 0), event.get("total", 0)
        if status in ("updated", "cached") and key in ("hero_rank", f"hero_{self.active_hero}"):
            self.view.set_hero(self.active_hero)
        if key == "augment_rank":
            if status == "updated":
                self.view.update_status("working", "已获取强化榜，正在同步基础资料。", 1)
            return
        if key == "icons":
            text = "正在核对英雄、装备和强化图标"
            if total:
                text += f"  {i}/{total}"
            done = 99
        elif key.startswith("hero_") and key != "hero_rank":
            hero = self.store.heroes().get(key[5:], {}).get("name", "英雄详情")
            action = {"fetching": "正在更新", "updated": "已更新", "cached": "已核对", "error": "更新失败"}[status]
            text = f"英雄详情  {i}/{total}   ·   {action}  {hero}"
            completed = i - int(status == "fetching")
            done = 4 + int(94 * completed / max(1, total))
        else:
            name = {"heroes": "英雄名单", "augments": "强化字典", "items": "装备资料", "hero_rank": "英雄榜"}[key]
            text = f"基础资料  {i}/{total}   ·   {name}"
            done = max(1, i - int(status == "fetching"))
        self.view.update_status("working", text, done)

    def on_updated(self, result):
        if result.get("request", self.cancel_update) is not self.cancel_update:
            return
        self.updating = False
        self.update_deadline = None
        if result.get("updated"):
            self.epoch += 1
            self.hide_cards()
            self.vision.configure(None)
            self.current_context = None
            self.vision.refresh_dictionary()
            self.view.reload_heroes()
            self.view.set_hero(self.active_hero)
            if companion := getattr(self, "companion", None):
                companion.reload()
            self.last_build_key = None
            self.build_retry_at = 0
        if result.get("timed_out"):
            count, total = result.get("hero_count", 0), result.get("hero_total", 0)
            detail = f"已核对 {count}/{total} 位英雄，" if total else ""
            self.view.update_status("error", f"更新超时。{detail}已保留可用数据，点击重试可继续。")
        elif result.get("rate_limited"):
            self.view.update_status("error", "腾讯 101 暂时限流，已保留进度，请稍后重试。")
        elif result.get("cancelled"):
            self.pending_update = True
            self.view.update_status("queued", "对局中已暂停下载，结束后将从上次进度继续。")
        elif result.get("complete"):
            date = result.get("stat_date") or "未提供"
            count = result.get("hero_count", len(self.store.heroes()))
            cached = result.get("hero_cached", 0)
            action = "英雄详情已是最新" if count and cached == count else "更新完成"
            seconds = f'   ·   {time.monotonic() - result["started"]:.1f} 秒' if "started" in result else ""
            self.view.update_status("success", f"{action}   ·   统计日期  {date}   ·   已核对 {count} 位英雄{seconds}")
        else:
            count = len(result.get("errors", []))
            text = "已有更新任务正在运行。" if result.get("busy") else (
                f"{count} 项更新失败，已保留可用数据。请检查网络与目录写入权限后重试。")
            self.view.update_status("error", text)

    def shutdown(self):
        if self.stop.is_set():
            return
        self.timer.stop()
        self.stop.set()
        self.cancel_update.set()
        self.vision.stop.set()
        self.epoch += 1
        self.current_context = None
        self.vision.configure(None)
        for key in (self.hotkey, getattr(self, "visibility_key", None), getattr(self, "feedback_key", None)):
            if key:
                key.unregister()
                if QApplication.instance() and isinstance(key, HotkeyFilter):
                    QApplication.instance().removeNativeEventFilter(key)
        if getattr(self.view, "tray", None):
            self.view.tray.hide()
        self.hide_cards()
        self.detail.hide()
        # Exiting in a match intentionally leaves item sets until a safe startup.
        if (not self.state.in_game and self.state.phase not in SHOP_PHASES and not win.find_game_window()
                and self.last_root and not self.builds_busy):
            self.build_writer.cleanup(self.last_root)
