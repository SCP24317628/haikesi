"""Controller race regressions without launching a game, GUI or network."""
from __future__ import annotations

import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from haikesi.controller import Controller, VisionLoop, SHOP_OPEN
from haikesi.game import GameState
from haikesi.recognition import FrameContext
from haikesi.vision.window import Rect
from haikesi.vision.wgc import CaptureError
from haikesi.capture_status import CaptureStatus, ProcessEvidence, TargetEvidence


class FakeSignal:
    def __init__(self):
        self.packets = []

    def emit(self, packet):
        self.packets.append(packet)


class DeferredThread:
    queue = []

    def __init__(self, target, **_):
        self.target = target

    def start(self):
        self.queue.append(self.target)


def bare_vision():
    obj = VisionLoop.__new__(VisionLoop)
    obj.lock = threading.Lock()
    obj.context = None
    obj.revision = 0
    obj.latest_event = None
    obj.latest_capture_event = None
    obj.capture_fingerprint = None
    obj.engine = None
    obj.engine_identity = None
    obj.dictionary_sha = None
    obj.resources = Path("unused")
    obj.directory = Path("unused")
    obj.probe = Mock()
    obj.probe.inspect.return_value = TargetEvidence(1,
        ProcessEvidence(100, r"D:\Game\League of Legends.exe", 8192, 0xFFFFFFFE, 5),
        ProcessEvidence(200, r"D:\Haikesi.exe", 8192, 0xFFFFFFFE, 1),
        window_class="RiotWindowClass", foreground=True, rect=(0, 0, 1920, 1080),
        monitors=((0, 0, 1920, 1080),), dpi_awareness=2)
    return obj


def harness():
    obj = SimpleNamespace()
    obj.pure_mode = False
    obj.state = GameState(connected=True, phase="ChampSelect", hero_id="157", game_id="1", is_hex=True,
                          queue_id=2400, game_root=Path("Game"))
    obj.observed_state = None
    obj.active_hero = "157"
    obj.manual_hero = None
    obj.epoch = 1
    obj.paused = False
    obj.current_context = None
    obj.capture_diagnostic = None
    obj.last_offer_time = 0
    obj.last_shop_time = 0
    obj.shop_overlay = Mock()
    obj.state_lock = threading.RLock()
    obj.stop = threading.Event()
    obj.cancel_update = threading.Event()
    obj.last_build_key = None
    obj.build_recheck_at = 0
    obj.manual_shop_pick = None
    obj.late_shop_write = False
    obj.cleanup_pending = False
    obj.builds_busy = False
    obj.build_operation = 0
    obj.build_failures = 0
    obj.build_retry_at = 0
    obj.last_root = Path("Game")
    obj.build_writer = Mock()
    obj.store = Mock()
    obj.store.metadata.return_value = {"sha256": "v1"}
    obj.store.heroes.return_value = {"157": {"id": "157", "name": "亚索"}, "17": {"id": "17", "name": "提莫"}}
    obj.store.hero_detail.return_value = {"builds": {}}
    obj.events = SimpleNamespace(builds=FakeSignal())
    obj.view = SimpleNamespace(shop=Mock(), update_status=Mock(), team=Mock(), set_hero=Mock(), reload_heroes=Mock(),
                               game_status=Mock())
    obj.vision = bare_vision()
    obj.detail = Mock()
    obj.detail.isVisible.return_value = False
    obj.sync_shortcuts = Mock()
    obj.cards = [Mock(row={"preferred": False}) for _ in range(4)]
    obj.hide_cards = Mock()
    obj.settings = {"auto_update": False, "manual_mode": False}
    obj.overlays_hidden = False
    obj.checked_startup = True
    obj.last_game_identity = None
    obj.was_in_game = False
    obj.startup_cleaned = True
    obj.pending_update = False
    obj.updating = False
    obj.show_status = Mock()
    obj.start_update = Mock()
    for name in ("prepare_builds", "submit_cleanup", "on_builds", "effective_hex", "session_id", "sync_rounds"):
        setattr(obj, name, MethodType(getattr(Controller, name), obj))
    return obj


class VisionAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.vision = bare_vision()
        self.ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", time.monotonic())
        self.vision.configure(self.ctx)
        self.signal = FakeSignal()

    def test_worker_revocation_invalidates_queued_offer_before_gui_receives_it(self):
        self.vision.publish(self.signal, self.ctx, (self.ctx, Mock(), ()))
        offer_packet = self.signal.packets[-1]
        self.vision.publish(self.signal, self.ctx, (False, True, False))
        controller = harness()
        controller.vision = self.vision
        controller.current_context = self.ctx
        with patch("haikesi.controller.recommend") as recommend:
            Controller.on_offer(controller, offer_packet)
        recommend.assert_not_called()

    def test_shop_reuses_ocr_and_drops_old_card_tracking(self):
        self.vision.store = Mock()
        self.vision.store.metadata.return_value = {"sha256": "snapshot"}
        with patch("haikesi.controller.RecognitionEngine") as factory, patch("haikesi.controller.ShopDetector") as detector:
            engine = factory.return_value
            detector.return_value.scan.side_effect = [True, True, False]
            engine.scan.return_value = "new-offer"
            self.assertIs(self.vision.infer("first", self.ctx), SHOP_OPEN)
            self.assertIs(self.vision.infer("second", self.ctx), SHOP_OPEN)
            detector.return_value.scan.assert_called_with("second", engine.detector.ocr)
            engine.scan.assert_not_called()
            self.assertEqual(engine.reset.call_count, 2)  # context change and first shop frame
            self.assertEqual(self.vision.infer("last", self.ctx), "new-offer")

    def test_current_shop_only_with_confirmed_hero_and_fresh_foreground(self):
        c = harness()
        c.vision = self.vision
        c.state = replace(c.state, phase="InProgress", in_game=True)
        c.current_context = self.ctx
        c.hide_cards = MethodType(Controller.hide_cards, c)
        rect = Rect(*self.ctx.geometry)
        self.vision.publish(self.signal, self.ctx, self.ctx)
        packet = self.signal.packets[-1]
        with patch("haikesi.controller.win.client_rect", return_value=rect), \
                patch("haikesi.controller.win.is_foreground", return_value=True) as active:
            Controller.on_shop_open(c, packet)
            c.shop_overlay.present.assert_called_once_with(c.store, "157", rect)
            c.shop_overlay.reset_mock()
            c.state = replace(c.state, hero_id=None)
            Controller.on_shop_open(c, packet)
            c.shop_overlay.hide.assert_called_once()
            c.state = replace(c.state, hero_id="157")
            active.return_value = False
            Controller.on_shop_open(c, packet)
            active.return_value = True
            with patch("haikesi.controller.time.monotonic", return_value=self.ctx.captured_at + .55):
                Controller.on_shop_open(c, packet)
            self.vision.publish(self.signal, self.ctx, None)
            Controller.on_shop_open(c, packet)
            c.shop_overlay.present.assert_not_called()

    def test_queued_old_hide_does_not_hide_new_offer(self):
        self.vision.publish(self.signal, self.ctx, None)
        hidden_packet = self.signal.packets[-1]
        self.vision.publish(self.signal, self.ctx, "new-offer")
        controller = harness()
        controller.vision = self.vision
        controller.current_context = self.ctx
        Controller.on_hidden(controller, hidden_packet)
        controller.hide_cards.assert_not_called()

    def test_foreground_clear_revokes_queued_event(self):
        self.vision.publish(self.signal, self.ctx, None)
        identity, revision, _ = self.signal.packets[-1]
        self.vision.configure(None)
        self.assertFalse(self.vision.current_event(identity, revision))
        self.vision.publish(self.signal, self.ctx, "old")
        self.assertEqual(len(self.signal.packets), 1)

    def test_matching_hidden_packet_is_applied(self):
        self.vision.publish(self.signal, self.ctx, (True, False, False))
        controller = harness()
        controller.vision = self.vision
        controller.current_context = self.ctx
        Controller.on_hidden(controller, self.signal.packets[-1])
        controller.hide_cards.assert_called_once_with((True, False, False))

    def test_dictionary_reloads_only_when_sha_changes(self):
        self.vision.store = Mock()
        self.vision.store.metadata.return_value = {"sha256": "old"}
        with patch("haikesi.controller.RecognitionEngine") as factory:
            self.vision.infer(None, self.ctx)
            self.vision.infer(None, self.ctx)
            self.assertEqual(factory.call_count, 1)
            self.vision.store.metadata.return_value = {"sha256": "new"}
            self.vision.infer(None, self.ctx)
            self.assertEqual(factory.call_count, 2)

    def test_hero_dictionary_change_alone_reloads_engine(self):
        self.vision.store = Mock()
        hashes = {"augments": "same", "heroes": "old"}
        self.vision.store.metadata.side_effect = lambda key: {"sha256": hashes[key]}
        with patch("haikesi.controller.RecognitionEngine") as factory:
            self.vision.infer(None, self.ctx)
            hashes["heroes"] = "new"
            self.vision.infer(None, self.ctx)
            self.assertEqual(factory.call_count, 2)

    def test_capture_error_does_not_enqueue_more_inference_while_old_one_runs(self):
        class StopAfterLoops:
            loops = 0
            def is_set(self):
                self.loops += 1
                return self.loops > 4
            def wait(self, _):
                return False
        self.vision.stop = StopAfterLoops()
        self.vision.events = SimpleNamespace(hidden=FakeSignal(), error=FakeSignal(), capture_status=FakeSignal())
        future = Mock()
        future.done.return_value = False
        pool = Mock()
        pool.submit.return_value = future
        received = SimpleNamespace(image=SimpleNamespace(shape=(1080, 1920, 3)), rect=Rect(0, 0, 1920, 1080),
                                   captured_at=time.monotonic(), sequence=1, generation=1)
        backend = Mock()
        backend.get.side_effect = [received, OSError("capture lost")]
        with patch("haikesi.controller.WindowCapture", return_value=backend), \
             patch("haikesi.controller.capture.grab") as desktop_grab, \
             patch("haikesi.controller.capture.is_blank", return_value=False), \
             patch("haikesi.controller.concurrent.futures.ThreadPoolExecutor", return_value=pool), \
             patch("haikesi.controller.win.is_foreground", return_value=True), \
             patch("haikesi.controller.win.client_rect", return_value=Rect(0, 0, 1920, 1080)):
            self.vision.run()
        self.assertEqual(pool.submit.call_count, 1)
        desktop_grab.assert_not_called()
        backend.close.assert_called_once()

    def test_background_resume_advances_capture_epoch(self):
        c = harness()
        c.current_context = self.ctx
        with patch("haikesi.controller.win.find_game_window", return_value=1), \
             patch("haikesi.controller.win.client_rect", return_value=Rect(0, 0, 1920, 1080)), \
             patch("haikesi.controller.win.is_foreground", return_value=False):
            Controller.tick(c)
            self.assertEqual(c.epoch, 2)
            self.assertIsNone(c.current_context)
            Controller.tick(c)
            self.assertEqual(c.epoch, 2)
        with patch("haikesi.controller.win.find_game_window", return_value=1), \
             patch("haikesi.controller.win.client_rect", return_value=Rect(0, 0, 1920, 1080)), \
             patch("haikesi.controller.win.is_foreground", return_value=True):
            Controller.tick(c)
        self.assertIn(":2", c.current_context.session_id)


class ShopLifecycleTests(unittest.TestCase):
    def setUp(self):
        DeferredThread.queue = []
        self.c = harness()
        self.patches = [patch("haikesi.controller.threading.Thread", DeferredThread),
                        patch("haikesi.controller.win.find_game_window", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def finish(self):
        DeferredThread.queue.pop(0)()
        self.c.on_builds(self.c.events.builds.packets[-1])

    def test_write_key_committed_only_after_success_and_failure_retries(self):
        self.c.build_writer.write.side_effect = [OSError("do not log this"), {"status": "written", "written": ["file"]}]
        self.c.prepare_builds()
        self.assertIsNone(self.c.last_build_key)
        self.finish()
        self.assertIsNone(self.c.last_build_key)
        self.assertGreater(self.c.build_retry_at, time.monotonic())
        self.c.prepare_builds()
        self.assertEqual(len(DeferredThread.queue), 0)
        self.c.build_retry_at = 0
        self.c.prepare_builds()
        self.finish()
        self.assertEqual(self.c.last_build_key, ("Game", "157", "v1"))
        self.assertEqual(self.c.build_writer.write.call_count, 2)

    def test_same_hero_rechecked_before_loading_and_again_in_game_without_rewriting(self):
        c = self.c
        c.build_writer.write.return_value = {"status": "unchanged", "written": ["a", "b", "c"]}
        with patch("haikesi.controller.time.monotonic", return_value=100) as now:
            c.prepare_builds()
            self.finish()
            now.return_value = 102
            c.prepare_builds()
            self.assertFalse(DeferredThread.queue)
            now.return_value = 103
            c.prepare_builds()
            self.finish()
            Controller.on_game(c, replace(c.state, phase="InProgress", in_game=True))
            self.finish()
            now.return_value = 111
            c.prepare_builds()
            self.assertFalse(DeferredThread.queue)
            now.return_value = 118
            c.prepare_builds()
            self.finish()
        self.assertEqual(c.build_writer.write.call_count, 4)
        self.assertFalse(c.late_shop_write)

    def test_pending_write_is_skipped_after_hero_changes(self):
        self.c.prepare_builds()
        self.c.active_hero = "17"
        self.c.state.hero_id = "17"
        DeferredThread.queue.pop(0)()
        self.c.build_writer.write.assert_not_called()
        self.assertEqual(self.c.events.builds.packets[-1]["result"]["status"], "superseded")

    def test_non_hex_selection_clears_previous_sets_before_launch_only(self):
        c = self.c
        c.startup_cleaned = False
        c.build_writer.cleanup.return_value = {"status": "cleaned", "removed": ["old"]}
        Controller.on_game(c, replace(c.state, is_hex=False, queue_id=None))
        self.assertFalse(DeferredThread.queue)
        Controller.on_game(c, replace(c.state, is_hex=False, queue_id=450))
        self.finish()
        c.build_writer.cleanup.assert_called_once()
        self.assertIn("仅支持", c.view.shop.setText.call_args.args[0])
        c.submit_cleanup()
        c.observed_state = replace(c.state, is_hex=True, queue_id=2400)
        self.finish()
        c.build_writer.cleanup.assert_called_once()

    def test_pending_write_observes_new_lcu_state_before_gui_delivery(self):
        self.c.prepare_builds()
        self.c.observed_state = GameState(connected=True, phase="InProgress", hero_id="157", in_game=True)
        DeferredThread.queue.pop(0)()
        self.c.build_writer.write.assert_not_called()

    def test_pending_cleanup_does_not_remove_new_selection_files(self):
        self.c.state.phase = "Lobby"
        self.c.submit_cleanup()
        self.c.observed_state = GameState(connected=True, phase="ChampSelect", hero_id="17", is_hex=True)
        DeferredThread.queue.pop(0)()
        self.c.build_writer.cleanup.assert_not_called()
        self.assertEqual(self.c.events.builds.packets[-1]["result"]["status"], "superseded")

    def test_old_completion_cannot_clear_busy_flag_or_publish_status(self):
        self.c.build_operation = 2
        self.c.builds_busy = True
        self.c.on_builds({"operation": 1, "kind": "write", "key": ("Game", "157", "v1"), "result": {"status": "written"}})
        self.assertTrue(self.c.builds_busy)
        self.c.view.shop.setText.assert_not_called()

    def test_hero_changed_after_write_does_not_publish_wrong_hero_status(self):
        self.c.prepare_builds()
        self.c.build_writer.write.return_value = {"status": "written"}
        DeferredThread.queue.pop(0)()
        self.c.state.hero_id = "17"
        self.c.active_hero = "17"
        self.c.on_builds(self.c.events.builds.packets[-1])
        self.assertIsNone(self.c.last_build_key)
        self.c.view.shop.setText.assert_not_called()

    def test_midgame_hero_detection_writes_once_and_rechecks_on_reconnect(self):
        c = self.c
        c.build_writer.write.return_value = {"status": "written", "written": ["a", "b", "c"]}
        unknown = replace(c.state, phase="InProgress", in_game=True, hero_id=None)
        with patch("haikesi.controller.win.find_game_window", return_value=731):
            Controller.on_game(c, unknown)
            self.assertFalse(DeferredThread.queue)  # previous manual selection is not this game's hero
            known = replace(unknown, hero_id="17")
            Controller.on_game(c, known)
            self.finish()
            self.assertIn("配装方案可能下局才显示", c.view.shop.setText.call_args.args[0])
            self.assertEqual(c.build_writer.write.call_args.args[1]["id"], "17")
            Controller.on_game(c, known)
            self.assertFalse(DeferredThread.queue)
            c.build_writer.write.return_value = {"status": "unchanged", "written": ["a", "b", "c"]}
            Controller.on_game(c, replace(known, phase="Reconnect"))
            self.finish()
            self.assertIn("配装方案可能下局才显示", c.view.shop.setText.call_args.args[0])
            c.submit_cleanup()
            c.build_writer.cleanup.assert_not_called()
        self.assertEqual(c.build_writer.write.call_count, 2)

    def test_loading_can_finish_an_earlier_pick_but_not_a_different_match(self):
        c = self.c
        c.prepare_builds()
        c.observed_state = replace(c.state, phase="GameStart", in_game=True)
        c.build_writer.write.return_value = {"status": "written", "written": ["a"]}
        self.finish()
        c.build_writer.write.assert_called_once()
        c.last_build_key = None
        c.prepare_builds()
        c.observed_state = replace(c.state, game_id="another-match")
        self.finish()
        c.build_writer.write.assert_called_once()
        self.assertIsNone(c.last_build_key)

    def test_non_hex_or_disconnected_or_unconfirmed_hero_never_writes(self):
        c = self.c
        for changes in ({"queue_id":450, "is_hex":False}, {"connected":False}, {"hero_id":None},
                        {"phase":"Lobby"}, {"game_root":None}):
            c.observed_state = replace(c.state, **changes)
            c.prepare_builds()
            self.assertFalse(DeferredThread.queue)
        c.build_writer.write.assert_not_called()

    def test_explicit_selection_only_applies_to_current_match(self):
        c = self.c
        c.state = replace(c.state, hero_id=None)
        c.settings = Mock()
        Controller.select_hero(c, "17", user_pick=False)
        self.assertFalse(DeferredThread.queue)
        Controller.select_hero(c, "17")
        c.build_writer.write.return_value = {"status":"written", "written":["a"]}
        self.finish()
        c.build_writer.write.assert_called_once()
        Controller.on_game(c, replace(c.state, game_id="new-game"))
        self.assertIsNone(c.manual_shop_pick)
        self.assertFalse(DeferredThread.queue)

    def test_dodge_during_queued_write_defers_cleanup_until_writer_returns(self):
        c = self.c
        Controller.on_game(c, c.state)
        self.assertTrue(c.builds_busy)
        Controller.on_game(c, replace(c.state, phase="Lobby", hero_id=None))
        self.assertTrue(c.cleanup_pending)
        self.finish()
        c.build_writer.write.assert_not_called()
        c.build_writer.cleanup.return_value = {"status":"cleaned"}
        self.finish()
        c.build_writer.cleanup.assert_called_once_with(Path("Game"))
        self.assertFalse(c.builds_busy)


class UpdateLifecycleTests(unittest.TestCase):
    def test_update_click_starts_feedback_before_network_and_ignores_duplicates(self):
        c = harness()
        c.offline = False
        with patch("haikesi.controller.win.find_game_window", return_value=None), \
                patch("haikesi.controller.threading.Thread") as thread:
            Controller.start_update(c, manual=True)
            self.assertTrue(c.updating)
            self.assertEqual(c.view.update_status.call_args.args[0], "checking")
            Controller.start_update(c, manual=True)
            self.assertEqual(thread.call_count, 1)
            Controller.on_progress(c, {"key":"hero_157", "index":23, "total":173, "status":"fetching"})
            phase, text, progress = c.view.update_status.call_args.args
            self.assertEqual(phase, "working")
            self.assertIn("亚索", text)
            self.assertIn("23/173", text)
            self.assertNotIn("hero_", text)
            self.assertTrue(0 < progress < 100)
            Controller.on_progress(c, {"key":"hero_rank", "index":4, "total":4, "status":"updated"})
            c.view.set_hero.assert_called_once_with("157")
            Controller.on_updated(c, {"complete":True, "stat_date":"2026-12-12"})
            self.assertFalse(c.updating)
            self.assertIn("2026-12-12", c.view.update_status.call_args.args[1])
            self.assertEqual(c.view.update_status.call_args.args[0], "success")

    def test_update_button_game_queue_and_offline_status(self):
        c = harness()
        c.offline = False
        with patch("haikesi.controller.win.find_game_window", return_value=1):
            Controller.start_update(c, manual=True)
        self.assertEqual(c.view.update_status.call_args.args[0], "queued")
        self.assertTrue(c.pending_update)
        self.assertFalse(c.updating)
        c.offline = True
        Controller.start_update(c, manual=True)
        self.assertEqual(c.view.update_status.call_args.args[0], "offline")

    def test_queued_old_lobby_does_not_start_updates_after_game_started(self):
        c = harness()
        c.pending_update = True
        old = GameState(connected=True, phase="Lobby", in_game=False)
        c.observed_state = GameState(connected=True, phase="InProgress", in_game=True)
        Controller.on_game(c, old)
        c.start_update.assert_not_called()
        self.assertIsNot(c.state, old)

    def test_partial_update_refreshes_dictionary_and_view(self):
        c = harness()
        c.vision = Mock()
        c.last_build_key = ("Game", "157", "old")
        Controller.on_updated(c, {"complete": False, "updated": ["heroes", "augments"], "errors": {"hero_157": "timeout"}})
        self.assertEqual(c.view.update_status.call_args.args[0], "error")
        c.view.reload_heroes.assert_called_once()
        c.view.set_hero.assert_called_once_with("157")
        c.vision.refresh_dictionary.assert_called_once()
        self.assertIsNone(c.last_build_key)
        self.assertEqual(c.epoch, 2)

    def test_cancelled_partial_update_also_refreshes_and_resumes_later(self):
        c = harness()
        c.vision = Mock()
        Controller.on_updated(c, {"cancelled": True, "updated": ["augments"]})
        self.assertTrue(c.pending_update)
        c.view.reload_heroes.assert_called_once()

    def test_confirmed_disconnected_game_end_resumes_pending_update(self):
        c = harness()
        c.was_in_game = True
        c.pending_update = True
        c.submit_cleanup = Mock()
        ended = GameState(connected=False, phase="Disconnected", in_game=False, game_root=Path("Game"))
        with patch("haikesi.controller.win.find_game_window", return_value=None):
            Controller.on_game(c, ended)
        self.assertFalse(c.was_in_game)
        c.submit_cleanup.assert_called_once()
        c.start_update.assert_called_once()


class CaptureLifecycleTests(unittest.TestCase):
    def run_capture(self, results, foreground=True, loops=3, target_override=None):
        vision = bare_vision()
        if target_override is not None:
            vision.probe.inspect.return_value = target_override
        ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", 100.0)
        vision.configure(ctx)
        class StopAfterLoops:
            count = 0
            def is_set(self):
                self.count += 1
                return self.count > loops
            def wait(self, _):
                return False
        vision.stop = StopAfterLoops()
        vision.events = SimpleNamespace(hidden=FakeSignal(), error=FakeSignal(), capture_status=FakeSignal())
        backend = Mock()
        backend.get.side_effect = results
        pool = Mock()
        future = Mock()
        future.done.return_value = False
        pool.submit.return_value = future
        foreground_options = {"side_effect": foreground} if isinstance(foreground, list) else {"return_value": foreground}
        with patch("haikesi.controller.WindowCapture", return_value=backend) as factory, \
             patch("haikesi.controller.capture.grab") as desktop_grab, \
             patch("haikesi.controller.capture.is_blank", return_value=False), \
             patch("haikesi.controller.concurrent.futures.ThreadPoolExecutor", return_value=pool), \
             patch("haikesi.controller.win.is_foreground", **foreground_options), \
             patch("haikesi.controller.time.monotonic", return_value=100.0):
            vision.run()
        desktop_grab.assert_not_called()
        return vision, backend, pool, factory

    @staticmethod
    def received(at=99.8, seq=1):
        return SimpleNamespace(image=SimpleNamespace(shape=(1080, 1920, 3)), rect=Rect(0, 0, 1920, 1080),
                               captured_at=at, sequence=seq, generation=1)

    def test_real_frame_timestamp_used_for_ocr_context_and_no_repeat_sequence(self):
        received = self.received()
        vision, backend, pool, factory = self.run_capture([received, received, received])
        factory.assert_called_once_with(1, max_age=.4)
        self.assertEqual(pool.submit.call_count, 1)
        self.assertEqual(pool.submit.call_args.args[2].captured_at, 99.8)
        backend.close.assert_called_once()
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "FRAME_READY")

    def test_no_fresh_frames_hide_recommendations_without_desktop_fallback(self):
        vision, backend, pool, _ = self.run_capture([self.received(), None, None])
        self.assertEqual(pool.submit.call_count, 1)
        self.assertIsNone(vision.events.hidden.packets[-1][2])
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "CAPTURE_WAITING_FRAMES")

    def test_old_wgc_frame_never_reaches_ocr(self):
        vision, backend, pool, _ = self.run_capture([self.received(at=98), self.received(at=98), self.received(at=98)])
        pool.submit.assert_not_called()
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "FRAME_STALE")

    def test_background_immediately_closes_session(self):
        vision, backend, pool, _ = self.run_capture([self.received()], foreground=[True, False, False])
        backend.close.assert_called_once()
        self.assertEqual(backend.get.call_count, 1)
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "TARGET_BACKGROUND")

    def test_access_denial_is_specific_and_does_not_invoke_ocr(self):
        vision, backend, pool, factory = self.run_capture([PermissionError("private diagnostic")])
        pool.submit.assert_not_called()
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "CAPTURE_ACCESS_DENIED")
        self.assertNotIn("private diagnostic", vision.events.capture_status.packets[-1][2].message)
        self.assertEqual(factory.call_count, 1)  # Scheduled backoff, not a tight retry loop.

    def test_low_integrity_access_error_explains_where_to_save_exe(self):
        target = bare_vision().probe.inspect.return_value
        target = replace(target, own_process=replace(target.own_process, integrity=4096),
                         process=replace(target.process, integrity=12288))
        denied = CaptureError("ACCESS_DENIED", "Windows 拒绝采集", 0x80070005)
        vision, backend, pool, _ = self.run_capture([denied], target_override=target)
        status = vision.events.capture_status.packets[-1][2]
        self.assertIn("低完整性", status.message)
        self.assertIn(r"%LOCALAPPDATA%\Programs\Haikesi", status.message)
        self.assertIn("Haikesi.exe", status.message)
        self.assertNotIn("ZIP", status.message)
        self.assertEqual(status.winerror, 0x80070005)

    def test_capture_failure_never_reports_running_while_inspecting_assistant(self):
        c = harness()
        c.state.phase, c.state.in_game = "InProgress", True
        c.capture_diagnostic = CaptureStatus("CAPTURE_ACCESS_DENIED", False, "Windows 拒绝采集")
        c.show_status = MethodType(Controller.show_status, c)
        c.current_context = None  # The user switched from the game to the assistant.
        c.show_status()
        self.assertIn("暂时看不到游戏画面", c.view.game_status.call_args.args[0])
        self.assertIn("无法读取画面", c.view.game_status.call_args.args[1])
        self.assertTrue(c.view.game_status.call_args.args[3])
        c.current_context = FrameContext("session", 1, (0, 0, 1920, 1080), "157", 100.0)
        c.capture_diagnostic = None
        c.show_status()
        self.assertNotIn("识别已开启", c.view.game_status.call_args.args[0])
        c.capture_diagnostic = CaptureStatus("FRAME_READY", True, "已恢复")
        c.show_status()
        self.assertIn("识别已开启", c.view.game_status.call_args.args[0])
        with patch("haikesi.controller.win.find_game_window", return_value=1), \
             patch("haikesi.controller.win.client_rect", return_value=Rect(0, 0, 1920, 1080)), \
             patch("haikesi.controller.win.is_foreground", return_value=False):
            Controller.tick(c)
        self.assertNotIn("识别已开启", c.view.game_status.call_args.args[0])
        self.assertIn("切回游戏", c.view.game_status.call_args.args[0])

    def test_client_window_does_not_become_game_mode_or_card_capture(self):
        target = bare_vision().probe.inspect.return_value
        target = replace(target, window_class="RCLIENT",
                         process=replace(target.process, executable=r"D:\Game\LeagueClientUx.exe"))
        vision, backend, pool, factory = self.run_capture([], target_override=target)
        factory.assert_not_called()
        pool.submit.assert_not_called()
        self.assertEqual(vision.events.capture_status.packets[-1][2].code, "TARGET_MISMATCH")

    def test_capture_status_authority_does_not_invalidate_card_hide_authority(self):
        vision = bare_vision()
        ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", 100.0)
        vision.configure(ctx)
        hidden = FakeSignal()
        vision.events = SimpleNamespace(capture_status=FakeSignal())
        vision.publish(hidden, ctx, None)
        identity, revision, _ = hidden.packets[-1]
        vision.publish_capture_status(ctx, CaptureStatus("CAPTURE_ACCESS_DENIED", False, "拒绝访问"))
        self.assertTrue(vision.current_event(identity, revision))

    def test_queued_access_error_is_rejected_after_worker_recovers(self):
        c = harness()
        ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", 100.0)
        c.current_context = ctx
        c.vision.configure(ctx)
        c.vision.events = SimpleNamespace(capture_status=FakeSignal())
        c.vision.publish_capture_status(ctx, CaptureStatus("CAPTURE_ACCESS_DENIED", False, "旧错误"))
        old = c.vision.events.capture_status.packets[-1]
        c.vision.publish_capture_status(ctx, CaptureStatus("FRAME_READY", True, "已恢复"))
        Controller.on_capture_status(c, old)
        self.assertIsNone(c.capture_diagnostic)
        c.hide_cards.assert_not_called()

    def test_capture_error_survives_regular_status_refresh_until_valid_frame(self):
        c = harness()
        ctx = FrameContext("session", 1, (0, 0, 1920, 1080), "157", 100.0)
        c.current_context = ctx
        c.vision.configure(ctx)
        c.vision.events = SimpleNamespace(capture_status=FakeSignal())
        c.show_status = MethodType(Controller.show_status, c)
        error = CaptureStatus("CAPTURE_ACCESS_DENIED", False, "请以一致权限重新启动")
        c.vision.publish_capture_status(ctx, error)
        Controller.on_capture_status(c, c.vision.events.capture_status.packets[-1])
        c.show_status()
        c.show_status()
        self.assertIn("同一账户", c.view.game_status.call_args.args[1])
        c.vision.publish_capture_status(ctx, CaptureStatus("FRAME_READY", True, "已恢复"))
        Controller.on_capture_status(c, c.vision.events.capture_status.packets[-1])
        self.assertNotIn("同一账户", c.view.game_status.call_args.args[1])
        self.assertIn("识别已开启", c.view.game_status.call_args.args[0])
        self.assertFalse(c.view.game_status.call_args.args[3])

    def test_old_window_capture_error_cannot_apply_to_new_session(self):
        c = harness()
        old = FrameContext("old", 1, (0, 0, 1920, 1080), "157", 100.0)
        c.vision.configure(old)
        c.vision.events = SimpleNamespace(capture_status=FakeSignal())
        c.vision.publish_capture_status(old, CaptureStatus("CAPTURE_ACCESS_DENIED", False, "旧窗口"))
        packet = c.vision.events.capture_status.packets[-1]
        c.current_context = FrameContext("new", 2, (0, 0, 1920, 1080), "157", 100.0)
        c.vision.configure(c.current_context)
        Controller.on_capture_status(c, packet)
        self.assertIsNone(c.capture_diagnostic)


if __name__ == "__main__":
    unittest.main()
