"""Offline acceptance check for the installed EXE, bound to its own test widget."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QWidget

from . import __version__
from .app import CardOverlay
from .capture_status import Win32Probe
from .controller import present_offer
from .data import DataStore
from .recognition import RecognitionEngine, VisualGuard
from .runtime import resources
from .shop_overlay import ShopOverlay
from .vision import window as win
from .vision.capture import is_blank
from .vision.detector import Calibration
from .vision.shop import ShopDetector
from .vision.wgc import DRAW_CAPTURE_BORDER, CaptureError, WindowCapture, _Target, borderless_status


class _Sample(QWidget):
    def __init__(self, titles):
        # WS_EX_NOACTIVATE makes this target ineligible for CreateForWindow.
        # Only suppress focus on show. The real overlay windows stay click-through.
        super().__init__(None, Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("海克斯助手 · 采集自检")
        self.resize(960, 540)
        self.titles = titles

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#101922"))
        painter.setPen(QColor("#edf2fa"))
        painter.drawText(20, 32, "海克斯助手  ·  本地采集自检")
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(16)
        painter.setFont(font)
        width, height = self.width(), self.height()
        boxes = Calibration.default(width, height, count=len(self.titles)).pixel_boxes(width, height)
        for title, (x0, y0, x1, y1) in zip(self.titles, boxes):
            painter.fillRect(x0 - 6, y0 - 90, x1 - x0 + 12, 224, QColor("#1b3145"))
            painter.drawText(x0, y0, x1 - x0, y1 - y0, Qt.AlignmentFlag.AlignCenter, title)
        painter.end()


class _SampleCapture(WindowCapture):
    """No external target argument. Only the test window in this process is eligible."""
    def __init__(self, sample: _Sample):
        self.sample = sample
        self.probe = Win32Probe()
        super().__init__(int(sample.winId()), max_age=.4)

    def _inspect(self):
        target = self.probe.inspect(self.hwnd)
        client, outer = win.client_rect(self.hwnd), win.window_rect(self.hwnd)
        if (not isinstance(self.sample, _Sample) or QWidget.find(self.hwnd) is not self.sample
                or target.process.pid != os.getpid() or not client or not outer):
            raise CaptureError("TEST_WINDOW_UNAVAILABLE", "采集自检窗口已关闭或不可见。")
        return _Target(self.hwnd, os.getpid(), target.process.started, target.window_class,
                       sys.executable, client, outer, None)


class _ShopSample(_Sample):
    opened = True

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor("#425b47"))
            if not self.opened:
                return
            painter.fillRect(214, 105, 852, 510, QColor("#051420"))
            font = QFont("Microsoft YaHei UI")
            font.setBold(True)
            font.setPixelSize(16)
            painter.setFont(font)
            painter.setPen(QColor("#f3deb0"))
            for i, label in enumerate(("推荐", "全部装备", "配装方案")):
                painter.drawText(264 + 128*i, 112, 118, 34, Qt.AlignmentFlag.AlignCenter, label)


def _check_shop(app, store, engine, result):
    sample, detector, strip = _ShopSample([]), ShopDetector(), ShopOverlay()
    sample.resize(1280, 720)
    try:
        sample.show()
        app.processEvents()
        with _SampleCapture(sample) as capture:
            deadline = time.monotonic() + 5
            last = 0
            while time.monotonic() < deadline:
                sample.update()
                app.processEvents()
                frame = capture.get(timeout=.05)
                if not frame or frame.sequence == last or is_blank(frame.image):
                    continue
                last = frame.sequence
                opened = detector.scan(frame.image, engine.detector.ocr)
                if opened != sample.opened:
                    continue
                if opened:
                    strip.present(store, "51", frame.rect)
                    app.processEvents()
                    if not strip.isVisible() or not win.window_rect(int(strip.winId())):
                        raise CaptureError("SHOP_NOT_DISPLAYED", "商店出装推荐条未显示。")
                    result.update(opened=True, hero=strip._guide.hero.name, sets=len(strip._guide.sets))
                    sample.opened = False
                else:
                    strip.hide()
                    app.processEvents()
                    result["closed"] = not strip.isVisible()
                    if result["closed"] and result["sets"] == 3:
                        return
                    break
            raise CaptureError("SHOP_CHECK_FAILED", "模拟商店识别或显示失败。")
    finally:
        strip.close()
        sample.close()
        app.processEvents()


def _check(app, store, engine, ids, result):
    augments = store.augments()
    titles = [augments[aid]["name"] for aid in ids]
    sample = _Sample(titles)
    cards = [CardOverlay(i) for i in range(4)]
    guard = VisualGuard()
    try:
        sample.show()
        app.processEvents()
        with _SampleCapture(sample) as capture:
            deadline = time.monotonic() + 5
            last_sequence = 0
            while time.monotonic() < deadline:
                sample.update()
                app.processEvents()
                frame = capture.get(timeout=.05)
                if frame is None or frame.sequence == last_sequence:
                    time.sleep(.02)
                    continue
                last_sequence = frame.sequence
                if is_blank(frame.image):
                    continue
                rect = frame.rect
                result.update(frame_size=[rect.width, rect.height], frames=last_sequence)
                origin = (rect.left, rect.top)
                offer = engine.scan(frame.image, origin)
                if offer is None:
                    continue
                result["recognized"] = list(offer.slots)
                if offer.slots != ids or offer.group_changed or any(offer.pending_columns):
                    continue
                guard.arm(frame.image, offer, origin)
                present_offer(cards, store, "157", offer, guard.changed(frame.image, origin), rect)
                app.processEvents()
                visible = [card for card in cards if card.isVisible() and win.window_rect(int(card.winId()))]
                result["overlays"] = [card.row["id"] for card in visible]
                result["preferred"] = [card.row["id"] for card in visible if card.row["preferred"]]
                if result["overlays"] == ids and len(result["preferred"]) == 1:
                    return
                raise CaptureError("OVERLAY_MISMATCH", "推荐框数量或排序不正确。")
            code = "NO_OFFER" if "frame_size" in result else "NO_FRAME"
            raise CaptureError(code, "未能从自检窗口中确认整组强化。")
    finally:
        for card in cards:
            card.close()
        sample.close()
        app.processEvents()


def run(app, output: Path) -> int:
    report = {"version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
              "scope": "own_window_wgc_ocr_overlay", "gameplay_validation": False,
              "border_requested": DRAW_CAPTURE_BORDER,
              "integrity": Win32Probe().process(os.getpid()).integrity, "cases": [], "passed": False}
    try:
        with tempfile.TemporaryDirectory(prefix="haikesi-capture-check-") as temporary:
            directory = Path(temporary)
            store = DataStore(resources() / "tencent", directory / "cache")
            engine = RecognitionEngine(store.augments(), resources() / "models", directory)
            for count in (3, 4):
                engine.reset(recalibrate=True)
                ids = ["1058", "1048", "1077", "1079"][:count]
                case = {"expected": ids}
                report["cases"].append(case)
                _check(app, store, engine, ids, case)
            report["synthetic_shop"] = {}
            _check_shop(app, store, engine, report["synthetic_shop"])
            report["passed"] = True
    except CaptureError as error:
        report.update(error=error.code, hresult=error.hresult)
    except Exception as error:
        report["error"] = type(error).__name__
        if not getattr(sys, "frozen", False):
            raise
    finally:
        report["borderless_access"] = borderless_status()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["passed"] else 1
