"""Coordinate local state, guarded OCR, Tencent updates and owned shop files."""
from __future__ import annotations

import concurrent.futures
import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Signal, QTimer, Qt
from PySide6.QtWidgets import QApplication

from .app import CardOverlay, DetailOverlay, HotkeyFilter, ReportNotice
from .builds import BuildWriter
from .data import UPDATE_BUDGET
from .destiny import DESTINY, DestinyClick, DestinyFrames
from .game import GameClient, GameState, LiveHeroResolver, IN_GAME_PHASES
from .companion import Companion
from . import draft_chat, match_chat
from .report_flow import DraftIntent, match_key
from .report_status import ReportStatus
from .draft_overlay import DraftRateOverlay, draft_rates
from .tab_panel import TabPanel
from .rounds import RoundTracker
from .maintenance import CAPTURE, MaintenanceDialog
from .recognition import RecognitionEngine, FrameContext, ResultGate, VisualGuard
from .recommendation import recommend
from .pentakill import SKILL_KEYS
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


def shop_target(state, manual_pick, *, read_only=False):
    """A confirmed match is required. Only the read-only panel can work without a game folder."""
    if not (state.connected and state.is_hex and state.phase in SHOP_PHASES and (state.game_root or read_only)):
        return None
    hero = state.hero_id
    if not hero and manual_pick and manual_pick[:2] == (state.game_root, state.game_id):
        hero = manual_pick[2]
    return (state.game_root, state.game_id, hero) if hero else None


class Events(QObject):
    game = Signal(object)
    destiny_frame = Signal(object)
    offer = Signal(object)
    shop_open = Signal(object)
    hidden = Signal(object)
    error = Signal(str)
    updated = Signal(object)
    progress = Signal(object)
    builds = Signal(object)
    capture_status = Signal(object)
    draft_result = Signal(object)
    match_result = Signal(object)


def present_offer(cards, store, hero_id, offer, revoked, rect, companion=None, *, pure_mode=False):
    """Keep confirmed positions stable. A changing column never shows an old score."""
    ids = [None if offer.group_changed or pending or (i < len(revoked) and revoked[i]) else aid
           for i, (aid, pending) in enumerate(zip(offer.slots, offer.pending_columns))]
    if pure_mode:
        rows = recommend(store, hero_id, ids, pure_mode=True)
        if companion:
            # Skill upgrades aren't ordinary augment picks or a new round.
            skills = any(aid in SKILL_KEYS or aid == "3176" for aid in ids)
            companion.record_choices(hero_id, [] if skills else ids)
    else:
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
    def __init__(self, events, store, resources, directory, *, watch_destiny=False):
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
        self.probe = Win32Probe()
        self.destiny = DestinyFrames(events.destiny_frame) if watch_destiny else None
        self.thread = threading.Thread(target=self.run, daemon=True, name="local-capture")
        self.thread.start()

    def configure(self, context):
        with self.lock:
            before = self.context.identity() if self.context else None
            after = context.identity() if context else None
            if before != after:
                self.revision += 1
                self.latest_event = (after, self.revision)
                self.latest_capture_event = (after, self.revision)
                self.capture_fingerprint = None
            self.context = context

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
        destiny = getattr(self, "destiny", None)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-ocr")
        future, source, last_identity = None, None, None
        failures, retry_at = 0, 0.0
        session, last_sequence = None, None
        no_frame_since = None
        initial_wait = restart_after = 1.6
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
            if destiny:
                destiny.clear()

        def close_session():
            nonlocal session, last_sequence, no_frame_since
            invalidate()
            current, session = session, None
            last_sequence = None
            no_frame_since = None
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
                    restart_after = initial_wait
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
                        now = time.monotonic()
                        if no_frame_since is None:
                            no_frame_since = now
                            invalidate()
                            self.publish(self.events.hidden, ctx, None)
                            self.publish_capture_status(ctx, CaptureStatus("CAPTURE_WAITING_FRAMES", False,
                                                        "窗口采集未返回有效新画面，推荐已隐藏；不会改抓桌面。", target,
                                                        checked.warnings))
                        elif now - no_frame_since >= restart_after:
                            # WGC can stop delivering without on_closed. Keep polling
                            # during backoff so a late frame can recover immediately.
                            close_session()
                            restart_after = min(5., restart_after * 2)
                        self.stop.wait(.1)
                        continue
                    no_frame_since = None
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
                    restart_after = initial_wait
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
                            if offer is SHOP_OPEN:
                                guard.clear()
                                missing_since = None
                                detector = getattr(self, "shop_detector", None)
                                bounds = detector.bounds(win.Rect(*source_ctx.geometry)) if detector else None
                                self.publish(self.events.shop_open, source_ctx, (source_ctx, bounds))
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
                            if destiny:
                                row = None if offer is SHOP_OPEN else offer
                                destiny.observe(source_ctx, source_frame, row, revoked if row else ())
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
    def __init__(self, view, store, settings, resources, directory, *, offline=False, pure_mode=False):
        super().__init__(view)
        self.view, self.store, self.settings = view, store, settings
        self.view.controller = self
        self.overlays_hidden = False
        self.resources, self.directory = resources, directory
        self.offline = offline
        self.pure_mode = pure_mode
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
        self.build_writer = None if pure_mode else BuildWriter(directory / "builds")
        self.cards = [CardOverlay(i) for i in range(4)]
        self.draft_rates = DraftRateOverlay() if pure_mode and not offline else None
        self.draft_received_at = None
        # Last confirmed champion-select snapshot.  LCU can briefly omit a
        # queue or disconnect while the same room remains on screen.  Keeping
        # this cache keyed by room/game identity prevents a blank frame without
        # allowing data from an older room to leak into the new one.
        self._draft_rate_state = None
        self._draft_rate_badges = ()
        self._draft_rate_identity = None
        self.shop_overlay = ShopOverlay(pure_mode=pure_mode)
        self.destiny_hint = ShopOverlay(pure_mode=True, hint=True) if pure_mode else None
        self.destiny_click = DestinyClick()
        self.destiny_match = None
        self.destiny_inferred = self.destiny_shown = False
        self.destiny_until = 0.
        self.destiny_timer = QTimer(self)
        self.destiny_timer.setInterval(16)
        self.destiny_timer.timeout.connect(self.sample_destiny)
        self.events.destiny_frame.connect(self.on_destiny_frame)
        self.detail = TabPanel() if pure_mode else DetailOverlay()
        self.rounds = RoundTracker(store) if pure_mode else None
        win.add_companion(int(self.detail.winId()))
        # Different IDs keep a delayed champion-select WM_HOTKEY out of the game.
        opts = self.view.options
        self.report_key = HotkeyFilter(self.report_hotkey, 0x484E, poll_fallback=True,
                                       shortcut=opts.get("report_hotkey", draft_chat.KEY))
        self.match_key = HotkeyFilter(self.send_match_report, 0x4850, poll_fallback=True,
                                      shortcut=opts.get("report_hotkey", draft_chat.KEY))
        self.opponent_key = HotkeyFilter(lambda: self.send_match_report(opponent=True), 0x4853,
                                         poll_fallback=True, binding=draft_chat.OPPONENT_KEY,
                                         shortcut=opts.get("opponent_hotkey", draft_chat.OPPONENT_KEY))
        self.opponent_registered = False
        self.opponent_cooldown = 0.
        self.draft_coach_key = HotkeyFilter(self.draft_coach_hotkey, 0x4851, poll_fallback=True,
                                            binding=draft_chat.COACH_KEY,
                                            shortcut=opts.get("coach_hotkey", draft_chat.COACH_KEY))
        self.match_coach_key = HotkeyFilter(lambda: self.send_match_report(coach=True), 0x4852,
                                            poll_fallback=True, binding=draft_chat.COACH_KEY,
                                            shortcut=opts.get("coach_hotkey", draft_chat.COACH_KEY))
        self.draft_coach_registered = self.match_coach_registered = False
        self.draft_coach_cooldown = self.match_coach_cooldown = 0.
        self.draft_registered = False
        self.draft_intent = self.no_replay = self.countdown = None
        self.draft_notice = ReportNotice()
        self.match_notice = ReportNotice()
        self.chat_guard = match_chat.ChatGuard()
        self.report_status = ReportStatus(directory)
        self.input_job = self.restore_job = None
        self.input_timer = QTimer(self)
        self.input_timer.setSingleShot(True)
        self.input_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.input_timer.timeout.connect(self.step_report_input)
        self.match_request = self.report_client = None
        self.match_cooldown = self.observed_at = 0.
        self.ready_accept_at = 0.0
        self.match_scope = self.match_registered = False
        self.shortcut_scope = None
        self.guide_timer = QTimer(self)
        self.guide_timer.setInterval(25)
        self.guide_timer.timeout.connect(self.poll_guide_keys)
        self.report_request = None
        self.report_cooldown = 0.0
        self.shortcuts = (self.report_key, self.match_key, self.opponent_key,
                          self.draft_coach_key, self.match_coach_key)
        for key in self.shortcuts:
            QApplication.instance().installNativeEventFilter(key)
        view.setup_tray(self)
        self.companion = Companion(self)
        self.companion.draft.report_requested.connect(self.send_draft_report)
        self.events.draft_result.connect(self.on_draft_report)
        self.events.match_result.connect(self.on_match_report)
        view.maintenance.clicked.connect(self.maintenance)
        self.vision = VisionLoop(self.events, store, resources, directory, watch_destiny=pure_mode)
        self.apply_settings()
        self.events.game.connect(self.on_game)
        self.events.game.connect(self.companion.observe)
        self.events.game.connect(self.watch_report)
        self.events.offer.connect(self.on_offer)
        self.events.shop_open.connect(self.on_shop_open)
        self.events.hidden.connect(self.on_hidden)
        self.events.capture_status.connect(self.on_capture_status)
        self.events.error.connect(view.show_notice)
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
        self.shop_overlay.options = opts
        self.detail.side = opts["tab_side"]
        self.vision.interval = (.16, .10, .07)[opts["speed"]]
        for card in self.cards:
            card.options = opts
            card.setWindowOpacity(opts["opacity"] / 100)
            card._presented_rect = None
            card.update()
        self.report_key.configure(opts.get("report_hotkey", draft_chat.KEY))
        self.match_key.configure(opts.get("report_hotkey", draft_chat.KEY))
        self.opponent_key.configure(opts.get("opponent_hotkey", draft_chat.OPPONENT_KEY))
        self.draft_coach_key.configure(opts.get("coach_hotkey", draft_chat.COACH_KEY))
        self.match_coach_key.configure(opts.get("coach_hotkey", draft_chat.COACH_KEY))
        self.companion.render()
        enabled = opts["report_enabled"] and not self.offline
        if not enabled:
            if self.match_request:
                self.report_status.record("disabled", flush=False)
            self.cancel_report_input()
            self.draft_intent = self.countdown = None
            self.draft_notice.hide()
            self.report_request = None
            self.match_request = None
            self.match_notice.hide()
        self.shortcut_scope = None
        self.companion.draft.configure_report(enabled, True, opts["report_games"])
        self.sync_shortcuts()

    def draft_foreground(self):
        return self.view.isActiveWindow() or win.is_foreground(win.find_client_window())

    def game_foreground(self):
        hwnd = win.find_game_window()
        return bool(hwnd and win.is_foreground(hwnd) and self.effective_hex())

    def sync_shortcuts(self, game_active=None):
        # RegisterHotKey reserves a combination system-wide. Release it on
        # Alt+Tab so the browser retains F6. Tab itself is never registered.
        if game_active is None:
            game_active = self.game_foreground()
        draft = (not self.offline and self.view.options["report_enabled"]
                 and draft_chat.selecting(self.state) and self.draft_foreground())
        scope = "draft" if draft else "game" if game_active and not self.offline else "idle"
        in_match = (scope == "game" and self.pure_mode and not self.offline
                    and self.view.options["report_enabled"] and match_chat.playing(self.state))
        if self.shortcut_scope == scope and self.match_scope == in_match:
            return
        self.shortcut_scope = scope
        self.match_scope, self.match_registered = in_match, False
        self.opponent_registered = False
        self.draft_registered = False
        self.draft_coach_registered = self.match_coach_registered = False
        if scope != "draft":
            self.draft_notice.hide()
            cancelled = draft_chat.selecting(self.state) and self.draft_intent and not self.draft_intent.failed
            if cancelled:
                self.draft_intent = None
            if cancelled or self.report_request is not None:
                self.report_request = None
                self.companion.draft.report_feedback("已离开选人窗口，停止本次简报。")
        if not in_match:
            if self.match_request:
                self.report_status.record("foreground_lost", flush=False)
            self.cancel_report_input()
            self.match_request = None
            self.countdown = None
            self.match_notice.hide()
        self.guide_timer.stop()
        for key in self.shortcuts:
            key.unregister()
        self.view.shortcut_conflicts = []
        if scope != "game":
            self.detail.hide()
        if scope == "draft":
            registered = self.draft_registered = self.report_key.register(draft_chat.KEY)
            self.draft_coach_registered = self.draft_coach_key.register(draft_chat.COACH_KEY)
            self.companion.draft.set_report_shortcut(registered)
            if registered or self.draft_coach_registered:
                self.guide_timer.start()
            self.view.shortcut_conflicts = [key.shortcut for key, ok in (
                (self.report_key, registered), (self.draft_coach_key, self.draft_coach_registered)) if not ok]
        elif scope == "game":
            if in_match:
                self.match_registered = self.match_key.register(draft_chat.KEY)
                self.opponent_registered = self.opponent_key.register(draft_chat.OPPONENT_KEY)
                self.match_coach_registered = self.match_coach_key.register(draft_chat.COACH_KEY)
                self.view.shortcut_conflicts = [key.shortcut for key, ok in (
                    (self.match_key, self.match_registered), (self.opponent_key, self.opponent_registered),
                    (self.match_coach_key, self.match_coach_registered)) if not ok]
                if not self.match_registered:
                    self.report_status.record("hotkey_conflict")
            # The scoreboard works independently of the F6 setting or a conflict.
            self.guide_timer.start()

    def poll_guide_keys(self):
        if self.stop.is_set():
            return
        if self.shortcut_scope == "draft":
            if not self.draft_foreground():
                self.sync_shortcuts()
            elif (self.draft_intent or self.report_request) and HotkeyFilter._down(0x1B):
                self.draft_intent = self.report_request = None
                self.draft_feedback("已取消后续简报和开局补发")
            else:
                self.report_key.poll_guide()
                self.draft_coach_key.poll_guide()
            return
        if self.shortcut_scope != "game":
            return
        if not self.game_foreground():
            self.sync_shortcuts(False)
            return
        if self.match_registered or self.match_coach_registered or self.opponent_registered:
            enter = 0x0D not in self.report_held_keys() and HotkeyFilter._down(0x0D)
            self.chat_guard.poll(self.state.game_id, enter, HotkeyFilter._down(0x1B))
            self.match_key.poll_guide()
            self.opponent_key.poll_guide()
            self.match_coach_key.poll_guide()
        if self.draft_intent and (self.chat_guard.editing or HotkeyFilter._down(0x1B)):
            self.draft_intent = None
            self.match_feedback("已取消开局补发")
        if self.match_request and (self.chat_guard.editing or self.report_input_busy()):
            self.cancel_report_input()
            self.match_request = self.countdown = None
            self.match_feedback("已取消本次队伍简报，请检查并关闭聊天框")
        self.sync_tab()

    def sync_rounds(self):
        tracker = getattr(self, "rounds", None)
        if tracker is None:
            return
        pages = self.companion
        j = pages.j
        if (j.key and self.state.in_game and self.state.is_hex
                and j.key == (self.state.game_root, self.state.game_id) and j.hero == self.active_hero):
            tracker.sync(j.key, j.hero, j.picks, pages.context(j.hero)[0])
            return tracker
        if not j.key or not self.state.in_game or (self.state.connected and self.state.queue_id is not None):
            tracker.reset()
        return None

    def sync_tab(self):
        # Passive state only. Keep Tab available to the game's own scoreboard.
        if (self.shortcut_scope != "game" or self.offline or not self.pure_mode
                or self.paused or self.overlays_hidden or self.stop.is_set()
                or not self.state.in_game or not self.active_hero or not self.effective_hex()
                or not HotkeyFilter._down(0x09)
                or any(HotkeyFilter._down(k) for k in (0x12, 0x11, 0x10, 0x5B, 0x5C, 0x1B))):
            if self.detail.isVisible():
                self.detail.hide()
            return
        hwnd = win.find_game_window()
        rect = win.client_rect(hwnd) if hwnd and win.is_foreground(hwnd) else None
        if not rect:
            self.detail.hide()
            return
        tracker = self.sync_rounds()
        picks, qualities = (tracker.picks, tracker.qualities) if tracker else ((), None)
        overlays = (*self.cards, self.shop_overlay, self.shop_overlay.destiny_list, self.destiny_hint)
        blocked = [w._presented_rect for w in overlays if w and w.isVisible() and w._presented_rect]
        if self.last_shop_time and self.shop_overlay.shop_bounds:
            blocked.append(self.shop_overlay.shop_bounds)
        self.detail.present(self.store, self.active_hero, rect, picks, qualities, blocked=blocked)
        if not win.is_foreground(hwnd) or win.client_rect(hwnd) != rect or not HotkeyFilter._down(0x09):
            self.detail.hide()

    def report_hotkey(self):
        if self.draft_registered and self.shortcut_scope == "draft" and self.draft_foreground():
            self.send_draft_report(hotkey=True)

    def draft_coach_hotkey(self):
        if self.draft_coach_registered and self.shortcut_scope == "draft" and self.draft_foreground():
            self.send_draft_report(coach=True)

    def draft_feedback(self, message, busy=False):
        self.companion.draft.report_feedback(message, busy)
        self.view.show_notice(message)
        if self.shortcut_scope == "draft" and not self.overlays_hidden:
            self.draft_notice.present(message, win.find_client_window(), 12000 if busy else 4000)

    def watch_report(self, state):
        if state is not self.state:
            return
        self.draft_received_at = time.monotonic() if state.phase == "ChampSelect" else None
        self.sync_draft_rates()
        if self.draft_intent and not self.draft_intent.observe(state, time.monotonic()):
            if self.draft_intent.request is None and not self.draft_intent.failed and draft_chat.selecting(state):
                self.report_status.record("draft_changed")
                self.draft_feedback("选人房间或阵容已变化，请确认后重试")
            self.draft_intent = None
        self.sync_shortcuts()
        if self.report_request and not draft_chat.same_team(self.report_request, state):
            self.report_request = None
            self.companion.draft.report_feedback("")
        intent = self.draft_intent
        if (intent and self.shortcut_scope == "draft" and not intent.failed
                and intent.request is None and self.report_request is None):
            if draft_chat.ready(state):
                self.send_draft_report(hotkey=True)
            elif time.monotonic() >= intent.wait_until:
                self.report_status.record("draft_expired", seats=len(intent.seats))
                intent.failed = True
                if intent.seats and state.game_id.isdecimal():
                    self.draft_feedback("选人队聊未就绪，开局核实后将补发一次")
                else:
                    self.draft_intent = None
                    self.draft_feedback("暂时无法核实本局队伍，未发送。请稍后重试")
        if not draft_chat.ready(state):
            self.report_cooldown = 0.0
            self.draft_coach_cooldown = 0.
        if not match_chat.playing(state):
            self.match_cooldown = 0.
            self.opponent_cooldown = 0.
            self.match_coach_cooldown = 0.
        if self.match_request and not self.match_request.matches(state):
            self.report_status.record("roster_changed", flush=False)
            self.cancel_report_input()
            self.match_request = self.countdown = None
            self.match_notice.hide()

    def report_held_keys(self):
        held = getattr(self.input_job, "held_vks", ())
        return held if isinstance(held, frozenset) else ()

    def report_input_busy(self):
        held = self.report_held_keys()
        return match_chat.busy(ignore=held) if held else match_chat.busy()

    def match_feedback(self, message, duration=4500):
        self.view.show_notice(message)
        if not self.overlays_hidden and self.game_foreground():
            self.match_notice.present(message, win.find_game_window(), duration)

    def match_active(self, request):
        with self.state_lock:
            now = time.monotonic()
            registered = (self.opponent_registered if request.opponent else
                          self.match_coach_registered if request.coach else self.match_registered)
            return (self.match_request is request and registered and not self.stop.is_set()
                    and now < request.deadline and now - self.observed_at <= 2.5
                    and request.matches(self.observed_state or self.state)
                    and win.foreground_window() == request.target[0])

    def send_match_report(self, *, automatic=False, coach=False, opponent=False):
        if opponent:
            if automatic or coach:
                return
            registered, cooldown = self.opponent_registered, self.opponent_cooldown
        elif coach:
            registered, cooldown = self.match_coach_registered, self.match_coach_cooldown
        else:
            registered, cooldown = self.match_registered, self.match_cooldown
        if (not registered or (coach and automatic) or self.offline or not self.view.options["report_enabled"]
                or self.match_request is not None or self.stop.is_set() or not self.game_foreground()):
            return
        limit = self.view.options["report_games"]
        if automatic:
            intent = self.draft_intent
            if not intent or not intent.may_submit(self.state, time.monotonic()):
                return
            limit = intent.limit
        if not coach and not opponent:
            self.draft_intent = None  # A cancelled or rejected submission is final.
        self.report_status.record("automatic" if automatic else "manual",
                                  seats=len(self.state.opponent_seats if opponent else self.state.match_seats),
                                  flush=False)
        if self.restore_job is not None:
            self.report_status.record("restore_pending")
            self.match_feedback("正在恢复剪贴板，请稍后重试")
            return
        if time.monotonic() < cooldown:
            self.report_status.record("cooldown")
            self.match_feedback("刚尝试过发送，10 秒内不会重复操作")
            return
        if opponent and not match_chat.opponents_ready(self.state):
            self.report_status.record("roster_unavailable")
            self.match_feedback(match_chat.NO_OPPONENTS)
            return
        if not match_chat.ready(self.state):
            self.report_status.record("roster_unavailable")
            self.match_feedback(match_chat.NO_TEAM)
            return
        if self.chat_guard.editing:
            self.report_status.record("chat_open")
            self.match_feedback("聊天框可能仍在编辑，关闭后重试")
            return
        target = match_chat.game_target()
        if not target:
            self.report_status.record("window_unverified")
            self.match_feedback("无法核实游戏窗口，请保持游戏在前台再试")
            return
        if match_chat.busy() or self.last_offer_time or self.last_shop_time:
            self.report_status.record("busy")
            self.match_feedback("请关闭聊天框、商店和选卡界面，回到游戏主画面再试")
            return
        req = match_chat.Request(replace(self.state), target, time.monotonic()+12, limit,
                                 automatic=automatic, coach=coach, opponent=opponent)
        with self.state_lock:
            client = self.report_client
            self.match_request = req
        self.report_status.record("query")
        self.match_feedback("选人未发出，正在准备开局补发 · Esc 取消" if automatic else
                            "正在核对对方排名，将发至所有人频道 · Esc 取消" if opponent else
                            "正在核对双方阵容，请勿打字或复制 · Esc 取消" if coach else
                            "正在核对己方战绩，请勿打字或复制 · Esc 取消", 12000)

        def work():
            try:
                if opponent:
                    result = match_chat.prepare_opponents(req.state, self.store, req.limit, client,
                                                          lambda: self.match_active(req))
                elif coach:
                    result = match_chat.prepare_coach(req.state, self.store, lambda: self.match_active(req))
                else:
                    result = match_chat.prepare(req.state, self.store, req.limit, client,
                                                lambda: self.match_active(req))
            except Exception:
                result = draft_chat.Result("未能核对阵容，未发送" if coach else "本次战绩查询失败，未发送简报")
            if not self.stop.is_set():
                self.events.match_result.emit((req, result))

        threading.Thread(target=work, name="match-report", daemon=True).start()

    def on_match_report(self, packet):
        req, result = packet
        if self.match_request is not req or self.stop.is_set() or self.countdown or self.input_job:
            return
        if req.automatic and result.text:
            if (not self.match_active(req) or not self.opening_ready() or match_chat.busy()
                    or self.chat_guard.editing or self.last_shop_time or self.last_offer_time):
                self.match_request = None
                self.report_status.record("input_blocked")
                self.match_feedback("本次补发已取消，可稍后手动发送")
                return
            # Give the player a full three seconds after the stats are available.
            now = time.monotonic()
            # A stalled countdown must not start typing long after the warning.
            req = self.match_request = replace(req, deadline=now+5)
            self.countdown = (req, result, now+3)
            self.report_status.record("warning", valid=result.valid_count)
            self.match_feedback("3 秒后逐行补发至己方队聊，请勿打字或复制 · Esc 取消", 5500)
            return
        self.finish_match_report(req, result)

    def opening_ready(self):
        live = self.companion.live
        seconds = live.get("game_time")
        return (not self.paused and not self.overlays_hidden and not self.detail.isVisible()
                and self.companion.j.key == (self.state.game_root, self.state.game_id)
                and time.monotonic() - self.companion.last_live <= 3
                and type(seconds) is int and 1 <= seconds <= 60
                and match_chat._verified_team(self.state, live))

    def poll_opening_report(self):
        if self.countdown:
            req, result, at = self.countdown
            if self.match_request is not req:
                self.countdown = None
            elif time.monotonic() >= at:
                self.countdown = None
                self.finish_match_report(req, result)
            return
        intent = self.draft_intent
        if (not intent or not self.match_registered or not self.game_foreground()
                or not intent.may_submit(self.state, time.monotonic())):
            return
        if self.chat_guard.editing or HotkeyFilter._down(0x1B):
            self.draft_intent = None
            self.match_feedback("已取消开局补发")
            return
        if (match_chat.ready(self.state) and self.opening_ready() and not self.last_shop_time
                and not self.last_offer_time and not match_chat.busy() and self.report_client is not None):
            self.send_match_report(automatic=True)

    def finish_match_report(self, req, result):
        if not result.text:
            self.match_request = None
            code = {match_chat.NO_TEAM: "live_mismatch", match_chat.NO_STATS: "no_history",
                    match_chat.NO_OPPONENTS: "live_mismatch", match_chat.NO_OPPONENT_STATS: "no_history",
                    match_chat.STALE: "expired"}.get(result.status, "query_failed")
            if req.opponent and result.status == match_chat.NO_OPPONENT_STATS:
                self.report_status.record(code, valid=result.valid_count)
                self.match_feedback(f"仅查到对方 {result.valid_count}/5 人的海斗战绩，未发送排名")
            else:
                self.report_status.record(code)
                self.match_feedback(result.status)
            return
        if not self.input_allowed(req):
            self.match_request = None
            self.report_status.record("input_blocked")
            self.match_feedback(match_chat.STALE)
            return
        # Once verified, allow the full input interval independently of lookup and countdown.
        req = self.match_request = replace(req, deadline=time.monotonic() + match_chat.INPUT_TIMEOUT)
        self.report_status.record("prepared", valid=result.valid_count, flush=False)
        try:
            self.input_job = match_chat.submit(req, result.text, lambda: self.input_allowed(req),
                                               int(self.view.winId()))
        except Exception:
            self.match_request = None
            self.report_status.record("invalid_format")
            self.match_feedback("简报格式异常，本次未输入")
            return
        action = (f"正在向所有人发送 {len(req.state.opponent_seats)} 行对方排名" if req.opponent else
                  "正在发送 1 条阵容建议" if req.coach else f"正在逐行发送{len(req.state.match_seats)} 人简报")
        self.match_feedback(f"{action}，请勿打字或复制 · Esc 取消",
                            int((match_chat.INPUT_TIMEOUT + .5) * 1000))
        self.step_report_input()

    def input_allowed(self, req):
        return (self.match_active(req) and not self.chat_guard.editing
                and not self.last_shop_time and not self.last_offer_time and not self.detail.isVisible()
                and self.view.options["report_enabled"] and not self.offline
                and (not req.automatic or (self.opening_ready() and self.match_notice.isVisible())))

    def step_report_input(self):
        job = self.input_job
        if not job:
            return
        try:
            stage = getattr(job, "stage", None)
            step = job.advance()
        except Exception:
            job.cancel()
            step = match_chat.Outcome("无法确认键盘输入，请查看聊天框。不会自动重发", True, "input_error")
        if type(step) is int:
            if not self.report_held_keys():
                self.report_status.record(stage, flush=False)
            self.input_timer.start(step)
            return
        if step.attempted:
            self.start_match_cooldown()
        self.input_job = self.match_request = None
        self.restore_job = job
        self.report_status.record(step.code, flush=False)
        self.restore_report_text()
        if self.restore_job:
            self.report_status.record("restore_pending")
        self.match_feedback(step.message)

    def start_match_cooldown(self):
        if self.match_request and self.match_request.opponent:
            self.opponent_cooldown = time.monotonic() + 10
        elif self.match_request and self.match_request.coach:
            self.match_coach_cooldown = time.monotonic() + 10
        else:
            self.match_cooldown = time.monotonic() + 10

    def cancel_report_input(self):
        if self.input_job is None:
            if self.match_request:
                self.report_status.record("cancelled")
            return
        self.input_timer.stop()
        job, self.input_job = self.input_job, None
        outcome = job.cancel()
        if outcome.attempted:
            self.start_match_cooldown()
        self.restore_job = job
        self.report_status.record(outcome.code, flush=False)
        self.restore_report_text()
        if self.restore_job:
            self.report_status.record("restore_pending")

    def restore_report_text(self):
        if self.restore_job is None:
            return
        clipboard_used = getattr(self.restore_job, "lease", None) is not None
        if self.restore_job.restore():
            self.restore_job = None
            self.report_status.record("restored_or_replaced" if clipboard_used else "keys_released")

    @staticmethod
    def _draft_rate_room_key(state):
        if state is None:
            return None
        return (str(state.game_id or ""), str(state.draft_room or state.draft_flow_id or ""))

    @staticmethod
    def _same_draft_rate_room(left, right):
        """Treat missing transient identifiers as unknown, never as a change."""
        if not left or not right:
            return True
        return all(not a or not b or a == b for a, b in zip(left, right))

    def _clear_draft_rate_cache_if_changed(self, state):
        current = self._draft_rate_room_key(state)
        if (self._draft_rate_identity and current and
                not self._same_draft_rate_room(self._draft_rate_identity, current)):
            self._draft_rate_state = None
            self._draft_rate_badges = ()
            self._draft_rate_identity = None

    def sync_draft_rates(self):
        # The visual layer is independent of report permissions, room and team
        # size.  Use a current valid snapshot when available, then retain that
        # same-room snapshot while LCU fills a queue field or reconnects.
        if self.draft_rates is None:
            return
        if self.paused or self.overlays_hidden or self.stop.is_set():
            self.draft_rates.hide()
            return
        current = self.observed_state or self.state
        self._clear_draft_rate_cache_if_changed(current)
        if current.phase != "ChampSelect" or current.in_game:
            self.draft_rates.hide()
            return
        ranks = self.companion.draft.ranks
        manual = bool(self.settings.get("manual_mode"))
        badges = draft_rates(current, ranks, manual=manual)
        if badges:
            self._draft_rate_state = current
            self._draft_rate_badges = tuple(badges)
            self._draft_rate_identity = self._draft_rate_room_key(current)
            self.draft_rates.sync(current, ranks, manual=manual, badges=badges)
            return
        cached = (self._draft_rate_state is not None and bool(self._draft_rate_badges)
                  and self._same_draft_rate_room(self._draft_rate_identity,
                                                 self._draft_rate_room_key(current)))
        if cached:
            self.draft_rates.sync(self._draft_rate_state, ranks, manual=manual,
                                  badges=self._draft_rate_badges)
        else:
            self.draft_rates.hide()

    def send_draft_report(self, *, hotkey=False, coach=False):
        """Only the stats binding can create a same-game fallback intent."""
        # A distinct request even when a setting is toggled between two polls.
        state = replace(self.state)
        if (self.offline or not self.view.options["report_enabled"] or self.stop.is_set()
                or not draft_chat.selecting(state) or self.report_request is not None):
            return
        if time.monotonic() < (self.draft_coach_cooldown if coach else self.report_cooldown):
            self.draft_feedback("刚尝试过发送，请稍后再发。")
            return
        limit = self.view.options["report_games"]
        if coach:
            if not draft_chat.ready(state):
                self.draft_feedback("请等本局阵容和队聊就绪后再试")
                return
            if self.draft_intent and not self.draft_intent.failed:
                self.draft_feedback("请先等战绩查询结束")
                return
            self.report_request = state
            self.draft_feedback("正在核对当前阵容和备选英雄…", busy=True)

            def coach_active():
                with self.state_lock:
                    latest = self.observed_state or self.state
                    return (not self.stop.is_set() and self.report_request is state
                            and draft_chat.same_team(state, latest) and latest.draft_seats == state.draft_seats)

            def coach_work():
                try:
                    result = draft_chat.send_coach(state, self.store, coach_active)
                except Exception:
                    result = draft_chat.Result("无法确认阵容建议发送结果，请查看队聊", uncertain=True)
                if not self.stop.is_set():
                    self.events.draft_result.emit((state, result, True))

            threading.Thread(target=coach_work, daemon=True, name="champ-select-report").start()
            return
        self.report_status.record("draft_key" if hotkey else "draft_button",
                                  seats=len(state.draft_seats), flush=False)
        if self.draft_rates is not None:
            badges = self.draft_rates.badges
            self.report_status.record("rates_visible" if badges and self.draft_rates.isVisible() else
                                      "rates_hidden" if state.draft_slots else "rates_empty", flush=False)
        if hotkey and self.no_replay != match_key(state) and state.game_id and self.pure_mode:
            if not self.draft_intent or self.draft_intent.failed:
                self.draft_intent = DraftIntent(state, limit, time.monotonic())
            limit = self.draft_intent.limit
        if not draft_chat.ready(state):
            wait = "队聊" if not state.draft_room else "己方阵容"
            self.report_status.record(state.draft_issue or ("draft_wait_room" if not state.draft_room
                                                            else "draft_wait_seats"),
                                      seats=len(state.draft_seats))
            if self.draft_intent:
                self.draft_feedback(f"正在等待本局{wait}就绪…", busy=True)
            else:
                self.draft_feedback(f"本局{wait}尚未就绪，请稍后重试")
            return
        if self.draft_intent:
            self.draft_intent.request = state
        self.report_request = state
        self.report_status.record("draft_current" if state.draft_flow_id else "draft_ready",
                                  seats=len(state.draft_seats))
        self.draft_feedback(f"正在核对己方 {len(state.draft_seats)} 人的海克斯匹配战绩…", busy=True)

        def active():
            with self.state_lock:
                return (not self.stop.is_set() and self.report_request is state
                        and draft_chat.same_team(state, self.observed_state or self.state))

        def work():
            try:
                result = draft_chat.send_report(state, self.store, limit, active)
            except Exception:
                result = draft_chat.Result("未能确认简报发送结果，请查看本局队聊。", uncertain=True)
            if not self.stop.is_set():
                self.events.draft_result.emit((state, result))

        threading.Thread(target=work, daemon=True, name="champ-select-report").start()

    def on_draft_report(self, packet):
        state, result = packet[:2]
        if self.stop.is_set():
            return
        if len(packet) == 3 and packet[2] is True:
            # Never resolve, replace, or create a pending F6 intent from a coach response.
            if self.report_request is state:
                self.report_request = None
                if result.text or result.uncertain:
                    self.draft_coach_cooldown = time.monotonic() + 5
                self.draft_feedback(result.status)
            return
        # The last read may finish after the loading screen started. Never
        # treat a pending write as a failure just because the draft UI closed.
        self.report_status.record(result.receipt or "draft_stopped", seats=len(state.draft_seats),
                                  valid=result.valid_count)
        intent = self.draft_intent
        if intent and intent.request is state:
            intent.request = None
            intent.failed = not (result.text or result.uncertain)
        if (result.text or result.uncertain) and match_key(state) == match_key(self.state):
            self.no_replay = match_key(state)
            self.draft_intent = None
        if self.report_request is not state:
            return
        self.report_request = None
        if result.text or result.uncertain:
            self.report_cooldown = time.monotonic() + 5
        if result.detail and result.roster == self.state.draft_seats:
            self.companion.draft.set_report_detail(result.detail)
        status = result.status
        if self.draft_intent and self.draft_intent.failed:
            status = "选人简报未发出，开局核实后将补发一次 · Esc 可取消"
        self.draft_feedback(status)

    def notice(self, message):
        self.view.show_notice(message)
        if self.view.tray and not self.current_context:
            self.view.tray.showMessage("海克斯助手", message)

    def toggle_overlays(self):
        self.overlays_hidden = not self.overlays_hidden
        self.epoch += 1
        self.hide_cards()
        self.detail.hide()
        self.tick()
        self.show_status()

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
                if self.settings.get("auto_accept") and observed.phase == "ReadyCheck":
                    now = time.monotonic()
                    if now >= self.ready_accept_at:
                        client.accept_ready_check()
                        self.ready_accept_at = now + 1.0
                elif observed.phase != "ReadyCheck":
                    self.ready_accept_at = 0.0
                if observed.in_game:
                    self.cancel_update.set()
                observed = resolver.resolve(observed, win.find_game_window(), self.store.heroes())
                with self.state_lock:
                    self.observed_state = observed
                    self.observed_at = time.monotonic()
                    self.report_client = client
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
        clear_rate_cache = getattr(self, "_clear_draft_rate_cache_if_changed", None)
        if clear_rate_cache:
            clear_rate_cache(state)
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
                if self.pure_mode:
                    self.view.shop.setText("按 P 打开商店查看出装参考" if state.hero_id else "选好英雄后可查看出装参考")
                else:
                    self.view.shop.setText("正在准备推荐出装" if state.hero_id else "选好英雄后自动推荐出装")
            elif state.phase in SHOP_PHASES:
                self.view.shop.setText("商店提示 · 仅支持海克斯大乱斗" if self.pure_mode else "商店配装 · 仅支持海克斯大乱斗")
            elif self.pure_mode:
                self.view.shop.setText("海克斯大乱斗 · 按 P 查看出装参考")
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
            if not self.pure_mode:
                self.submit_cleanup()
        elif not self.pure_mode and state.connected and state.game_root and cleanup_phase(state) and not self.startup_cleaned:
            self.startup_cleaned = True
            self.submit_cleanup()
        if not self.pure_mode and state.phase in SHOP_PHASES and state.is_hex:
            self.cleanup_pending = False
            self.prepare_builds()
        program = getattr(self, "program_update", None)
        if not self.checked_startup and not (program and program.startup_check()):
            self.checked_startup = True
            if self.settings.get("auto_update") and self.store.due():
                self.start_update()
        elif self.pending_update and not self.updating and not state.in_game and not win.find_game_window():
            self.start_update()
        self.show_status()

    def show_status(self):
        s, diagnostic = self.state, self.capture_diagnostic
        active = self.current_context is not None or (s.in_game and self.effective_hex())
        running = s.is_hex and s.phase in SHOP_PHASES
        attention = False
        detail = "按住 Tab 查看本局速览，按 P 打开商店查看出装。"
        if self.paused:
            message, detail = "识别已暂停", "点击「继续识别」恢复局内提示。"
        elif self.overlays_hidden:
            message, detail = "局内提示已隐藏", "可在托盘菜单点「隐藏 / 恢复局内提示」。"
        elif active and diagnostic and not diagnostic.allowed and diagnostic.code not in (
                "TARGET_BACKGROUND", "CAPTURE_WAITING_FRAMES"):
            attention = True
            message = "暂时看不到游戏画面"
            detail = CAPTURE.get(diagnostic.code, "切回游戏，确认画面完整可见。仍无提示时，试试无边框或窗口化。")
            if diagnostic.code == "OCR_UNAVAILABLE":
                message = "暂时读不到卡名"
        elif active and not self.current_context:
            message = "切回游戏继续识别"
        elif active and not (diagnostic and diagnostic.allowed):
            message = "正在等待游戏画面"
        elif active:
            message = "对局中 · 识别已开启"
            if borderless_status() in ("denied_by_system", "denied_by_user", "not_declared"):
                detail += " Windows 可能在游戏窗口边缘显示黄色提示。"
        elif running and s.phase == "ChampSelect":
            message = "正在选人"
            detail = ("选人界面自动显示己方和可用英雄的腾讯 101 胜率。" if self.pure_mode
                      else "点击「选人搭配」查看阵容、备选英雄和核心强化。")
        elif self.pure_mode and s.phase == "ChampSelect" and s.connected and s.queue_id is None and s.draft_slots:
            message = "正在选人 · 模式未确认"
            detail = "切回选人界面查看英雄胜率。若客户端仍未提供英雄，可在顶部搜索框选择英雄。"
        elif s.connected:
            message = "已连接英雄联盟" if s.is_hex else "等待海克斯大乱斗"
            if s.queue_id is not None and not s.is_hex:
                detail = "当前模式不支持自动识别和商店提示。可随时查看英雄攻略。"
        else:
            message = "等待游戏启动"
            detail = "打开英雄联盟后自动连接。也可以先搜索英雄查看攻略。"
        self.view.game_status(message, detail, running, attention)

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
            if getattr(self, "destiny_hint", None):
                self.cancel_destiny()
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
        if not self.pure_mode and self.state.phase in SHOP_PHASES and self.state.is_hex:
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
        game_active = bool(foreground and rect and self.effective_hex())
        if getattr(self, "draft_rates", None) is not None:
            self.sync_draft_rates()
        self.sync_shortcuts(game_active)
        if getattr(self, "restore_job", None) is not None:
            self.restore_report_text()
        if getattr(self, "match_request", None) and (not self.match_active(self.match_request)
                or self.report_input_busy() or self.last_offer_time or self.last_shop_time):
            self.cancel_report_input()
            self.match_request = self.countdown = None
            self.match_feedback("已取消本次队伍简报，请检查并关闭聊天框")
        if getattr(self, "draft_intent", None) or getattr(self, "countdown", None):
            self.poll_opening_report()
        self.sync_rounds()
        if not game_active or self.paused or self.overlays_hidden:
            self.detail.hide()
        allowed = not self.paused and not self.overlays_hidden and game_active
        if not allowed and getattr(self, "destiny_hint", None):
            self.cancel_destiny()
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
            return
        geometry = (rect.left, rect.top, rect.width, rect.height)
        ctx = FrameContext(self.session_id(), hwnd, geometry, self.active_hero, time.monotonic())
        changed = self.current_context is None or ctx.identity() != self.current_context.identity()
        if changed and self.current_context is not None:
            self.hide_cards()
            if self.destiny_hint:
                self.cancel_destiny()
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
        if getattr(self, "destiny_hint", None):
            self.sync_destiny(rect)

    def cancel_destiny(self):
        self.destiny_click.clear()
        self.destiny_timer.stop()
        self.destiny_hint.hide()
        self.destiny_until = 0.

    def destiny_target(self):
        state, j = self.state, self.companion.j
        if (not state.in_game or not state.is_hex or not j.key or j.hero != self.active_hero
                or j.key != (state.game_root, state.game_id)):
            return None
        return self.companion.generation, j.key, j.hero

    def on_destiny_frame(self, packet):
        ctx, card, gone = packet
        current = self.current_context
        if not current or current.identity() != ctx.identity():
            return
        if (not self.destiny_target() or self.paused or self.overlays_hidden or self.stop.is_set()
                or not 0 <= time.monotonic() - ctx.captured_at <= .55
                or win.foreground_window() != ctx.hwnd):
            self.destiny_click.clear()
            return
        if card and self.destiny_inferred:
            # The card returned: never keep an inferred shop hint for a reroll.
            self.destiny_inferred = False
        if self.companion.live.get("selection_field") or self.companion.j.automatic:
            self.destiny_click.clear()
            return
        if self.destiny_click.frame(ctx, card, gone):
            self.destiny_inferred = True
        if self.destiny_click.card and not self.destiny_timer.isActive():
            self.destiny_timer.start()
            self.sample_destiny()

    def sample_destiny(self):
        ctx, click = self.current_context, self.destiny_click
        if (not ctx or click.identity != ctx.identity() or self.paused or self.overlays_hidden
                or self.stop.is_set() or win.foreground_window() != ctx.hwnd):
            click.clear()
        else:
            down = win.left_button_down()
            click.sample(time.monotonic(), down, win.cursor_pos() if down or click.button else None)
        if not click.card:
            self.destiny_timer.stop()

    def sync_destiny(self, rect):
        target = self.destiny_target()
        if self.destiny_match != target:
            self.cancel_destiny()
            self.destiny_match = target
            self.destiny_inferred = self.destiny_shown = False
        if not target:
            if self.last_shop_time:
                self.shop_overlay.set_context()
                self.destiny_hint.hide()
            return
        pages = self.companion
        if pages.live.get("selection_field") or pages.j.automatic or DESTINY in pages.j.picks:
            self.destiny_inferred = False
        if self.last_shop_time:
            # A late selection (including a correction) affects only the left list.
            self.shop_overlay.set_context(selected=pages.j.picks, inferred=self.destiny_inferred)
        if not self.destiny_inferred and DESTINY not in pages.j.picks:
            self.destiny_hint.hide()
            self.destiny_shown = False
            return
        now = time.monotonic()
        if self.last_shop_time:
            # Opening the shop replaces the short notice with the persistent list.
            self.destiny_shown = True
            self.destiny_hint.hide()
        elif self.last_offer_time or (self.capture_diagnostic and not self.capture_diagnostic.allowed):
            self.destiny_hint.hide()
        elif not self.destiny_shown:
            self.destiny_shown = True
            self.destiny_until = now + 8.
            self.destiny_hint.set_context(selected=pages.j.picks, inferred=self.destiny_inferred)
            self.destiny_hint.present(self.store, self.active_hero, rect)
        elif now >= self.destiny_until:
            self.destiny_hint.hide()

    def on_shop_open(self, packet):
        identity, revision, payload = packet
        ctx, bounds = payload if isinstance(payload, tuple) else (payload, None)
        current = self.current_context
        if (not current or current.identity() != identity or not self.vision.current_event(identity, revision)
                or self.paused or not win.is_foreground(ctx.hwnd) or self.stop.is_set()):
            return
        # A saved manual preference is never evidence of this match's champion.
        target = shop_target(self.state, self.manual_shop_pick, read_only=self.pure_mode)
        rect = win.client_rect(ctx.hwnd)
        if (not target or target[2] != ctx.hero_id or ctx.hero_id != self.active_hero
                or not rect or (rect.left, rect.top, rect.width, rect.height) != ctx.geometry
                or not 0 <= time.monotonic() - ctx.captured_at <= .5):
            self.hide_cards()
            return
        if not self.last_shop_time:
            self.hide_cards()
        self.last_shop_time = ctx.captured_at
        if getattr(self, "destiny_hint", None):
            self.sync_destiny(rect)
        elif companion := getattr(self, "companion", None):
            self.shop_overlay.set_context(*companion.context(ctx.hero_id))
        self.shop_overlay.shop_bounds = bounds
        self.shop_overlay.present(self.store, ctx.hero_id, rect)
        if getattr(self, "detail", None) and self.detail.isVisible():
            self.sync_tab()

    def on_offer(self, packet):
        identity, revision, payload = packet
        if not self.vision.current_event(identity, revision):
            return
        ctx, offer, revoked = payload
        current = self.current_context
        if (not current or current.identity() != ctx.identity() or time.monotonic() - ctx.captured_at > 2
                or ctx.session_id != self.session_id() or ctx.hero_id != self.active_hero
                or not win.is_foreground(ctx.hwnd) or self.paused):
            return
        rect = win.client_rect(ctx.hwnd)
        if not rect or (rect.left, rect.top, rect.width, rect.height) != ctx.geometry:
            return
        self.shop_overlay.hide()
        if getattr(self, "destiny_hint", None):
            self.destiny_hint.hide()
        self.last_shop_time = 0.0
        present_offer(self.cards, self.store, self.active_hero, offer, revoked, rect,
                      getattr(self, "companion", None), pure_mode=self.pure_mode)
        if tracker := self.sync_rounds():
            j = self.companion.j
            tracker.offer(j.key, j.hero, offer, revoked=revoked)
        self.last_offer_time = time.monotonic()
        if self.detail.isVisible():
            self.sync_tab()

    def on_hidden(self, packet):
        identity, revision, revoked = packet
        current = self.current_context
        if (not current or current.identity() != identity or
                not self.vision.current_event(identity, revision)):
            return
        self.hide_cards(revoked)

    def hide_cards(self, revoked=None):
        if getattr(self, "rounds", None) is not None:
            self.rounds.hide()
        if companion := getattr(self, "companion", None):
            companion.withdraw_choices(revoked)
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

    def prepare_builds(self):
        if self.pure_mode:
            return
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
        if self.pure_mode:
            return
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
            hint = "中途启动，配装方案可能下局才显示" if self.late_shop_write else "按 P → 配装方案 → 海克斯助手"
            self.view.shop.setText(f'{name} · 已备好 {len(result.get("written", []))} 套出装\n{hint}')
        elif status == "cleaned":
            self.last_build_key = None
            if self.state.phase == "ChampSelect" and not self.state.is_hex:
                self.view.shop.setText("商店配装 · 仅支持海克斯大乱斗")
            else:
                self.view.shop.setText("上局推荐出装已收起" if result.get("removed") else "选好英雄后自动推荐出装")
        else:
            self.view.shop.setText("商店配装：" + result.get("message", status or "未知状态"))

    def start_update(self, manual=False):
        started = time.monotonic()
        if self.offline:
            self.view.update_status("offline", "正在使用离线数据。")
            return
        if self.updating:
            return
        with self.state_lock:
            current = self.observed_state or self.state
        if current.in_game or win.find_game_window():
            self.pending_update = True
            self.view.update_status("queued", "腾讯 101 更新已排队，对局结束后自动继续。")
            return
        self.pending_update = False
        self.updating = True
        self.update_deadline = deadline = started + UPDATE_BUDGET
        self.cancel_update = request = threading.Event()
        priority = self.active_hero
        self.view.update_status("checking", "正在检查腾讯 101 数据，最多等待 15 秒。")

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
                self.view.update_status("working", "腾讯 101 强化榜已更新，正在更新英雄和装备。", 1)
            return
        if key == "icons":
            text = "正在更新英雄、装备和强化图标"
            if total:
                text += f"  {i}/{total}"
            done = 99
        elif key.startswith("hero_") and key != "hero_rank":
            hero = self.store.heroes().get(key[5:], {}).get("name", "英雄详情")
            action = {"fetching": "正在更新", "updated": "已更新", "cached": "已是最新", "error": "更新失败"}[status]
            text = f"英雄详情  {i}/{total}   ·   {action}  {hero}"
            completed = i - int(status == "fetching")
            done = 4 + int(94 * completed / max(1, total))
        else:
            name = {"heroes": "英雄名单", "augments": "强化名称", "items": "装备资料", "hero_rank": "英雄榜"}[key]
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
            detail = f"已检查 {count}/{total} 位英雄，" if total else ""
            self.view.update_status("error", f"更新超时。{detail}已保留可用数据，点击重试可继续。")
        elif result.get("rate_limited"):
            self.view.update_status("error", "数据服务繁忙，已保留进度，请稍后再试。")
        elif result.get("cancelled"):
            self.pending_update = True
            self.view.update_status("queued", "对局中已暂停下载，结束后将从上次进度继续。")
        elif result.get("complete"):
            date = result.get("stat_date") or "未提供"
            count = result.get("hero_count", len(self.store.heroes()))
            cached = result.get("hero_cached", 0)
            action = "英雄详情已是最新" if count and cached == count else "更新完成"
            seconds = f'   ·   {time.monotonic() - result["started"]:.1f} 秒' if "started" in result else ""
            self.view.update_status("success", f"腾讯 101 {action}   ·   统计日期  {date}   ·   {count} 位英雄{seconds}")
        else:
            count = len(result.get("errors", []))
            text = "已有更新任务正在运行。" if result.get("busy") else (
                f"{count} 项更新失败，已保留可用数据。请检查网络后重试。")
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
        self.guide_timer.stop()
        if getattr(self, "input_job", None):
            self.cancel_report_input()
        if getattr(self, "restore_job", None):
            # Even on exit let queued paste events consume the temporary text first.
            for _ in range(25):
                self.restore_report_text()
                if not self.restore_job:
                    break
                time.sleep(.04)
        if getattr(self, "match_notice", None) is not None:
            self.draft_intent = self.countdown = self.match_request = None
            self.match_notice.hide()
            self.draft_notice.hide()
        if getattr(self, "draft_rates", None) is not None:
            self.draft_rates.hide()
        if getattr(self, "destiny_hint", None):
            self.cancel_destiny()
        for key in self.shortcuts:
            if key:
                key.unregister()
                if QApplication.instance() and isinstance(key, HotkeyFilter):
                    QApplication.instance().removeNativeEventFilter(key)
        if getattr(self.view, "tray", None):
            self.view.tray.hide()
        self.hide_cards()
        self.detail.hide()
        # Exiting in a match intentionally leaves item sets until a safe startup.
        if (not self.pure_mode and not self.state.in_game and self.state.phase not in SHOP_PHASES and not win.find_game_window()
                and self.last_root and not self.builds_busy):
            self.build_writer.cleanup(self.last_root)
