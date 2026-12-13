"""Local-only OCR orchestration and independent stale-result guards.

Detector/capture algorithms are adapted from AramHex (MIT). Only algorithms
are reused; the caller supplies Tencent's current augment dictionary.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .vision.detector import AugmentDetector, Offer, fingerprint, fp_changed
from .vision.matcher import NameMatcher
from .vision.ocr import OCR
from .vision.window import Rect


@dataclass(frozen=True)
class FrameContext:
    session_id: str
    hwnd: int
    geometry: tuple[int, int, int, int]
    hero_id: str | None
    captured_at: float
    layout_version: int = 0

    def identity(self):
        return self.session_id, self.hwnd, self.geometry, self.hero_id, self.layout_version


class ResultGate:
    """Use on the GUI thread. Reject old sessions, layouts and late frames.

    ``set_context(current)`` updates the authoritative live context. ``accept``
    also rejects completion arriving older than an already published frame.
    Call ``clear`` on pause/background; set a new context when foreground again.
    """
    def __init__(self, max_age: float = 2.0):
        self.max_age = min(float(max_age), 2.0)
        self.current: FrameContext | None = None
        self.last_accepted = -math.inf

    def set_context(self, context: FrameContext) -> None:
        if self.current is None or context.identity() != self.current.identity():
            self.last_accepted = -math.inf
        self.current = context

    def clear(self) -> None:
        self.current = None
        self.last_accepted = -math.inf

    def accept(self, context: FrameContext, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        age = now - context.captured_at
        if (self.current is None or self.current.identity() != context.identity()
                or not math.isfinite(age) or not 0 <= age <= self.max_age
                or context.captured_at < self.last_accepted):
            return False
        self.last_accepted = context.captured_at
        return True


class VisualGuard:
    """Keep per-column revocation latched between OCR observations.

    ``arm(frame, offer, origin)`` records the current confirmed offer.
    ``changed(current_frame, origin)`` returns a latched per-column mask.
    A pending or unknown column stays revoked until
    ``arm`` receives a NEW real OCR observation with no pending flag for it.
    Cached observations never clear revoked columns. Card art and titles animate,
    so pixel differences must not independently revoke a confirmed identity;
    the detector's consecutive OCR confirmation owns identity changes. Invalid
    crops and geometry changes still revoke immediately, while persistent OCR
    misses are expired by VisionLoop within 350 ms.
    """
    def __init__(self):
        self.clear()

    def clear(self) -> None:
        self.boxes: tuple = ()
        self.fingerprints: tuple = ()
        self.revoked: tuple[bool, ...] = ()
        self.observation = -1
        self.shape = None
        self.origin = None

    @staticmethod
    def _crop(frame, box, origin):
        if box is None:
            return None
        x0, y0, x1, y1 = box
        x0, x1 = x0-origin[0], x1-origin[0]
        y0, y1 = y0-origin[1], y1-origin[1]
        h, w = frame.shape[:2]
        if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
            return None
        return frame[y0:y1, x0:x1]

    def arm(self, frame: np.ndarray, offer: Offer, origin=(0, 0)) -> None:
        if offer.observation == self.observation and self.boxes:
            return
        self.boxes = tuple(offer.boxes)
        self.origin, self.shape = tuple(origin), frame.shape[:2]
        crops = [self._crop(frame, box, origin) for box in self.boxes]
        self.fingerprints = tuple(None if crop is None else fingerprint(crop) for crop in crops)
        self.revoked = tuple(bool(pending or aid is None or fp is None or offer.group_changed)
                             for pending, aid, fp in zip(offer.pending_columns, offer.slots, self.fingerprints))
        self.observation = offer.observation

    def changed(self, frame: np.ndarray, origin=(0, 0), *, now=None) -> tuple[bool, ...]:
        now = time.monotonic() if now is None else now
        if tuple(origin) != self.origin or frame.shape[:2] != self.shape:
            self.revoked = (True,) * len(self.boxes)
            return self.revoked
        updated = []
        for old, box, already in zip(self.fingerprints, self.boxes, self.revoked):
            crop = self._crop(frame, box, origin)
            updated.append(already or crop is None or old is None)
        self.revoked = tuple(updated)
        return self.revoked

    def unchanged(self, frame: np.ndarray, origin=(0, 0)) -> bool:
        return bool(self.boxes) and not any(self.changed(frame, origin))


class RecognitionEngine:
    def __init__(self, augments: dict, model_dir: Path, state_dir: Path, *, ocr=None):
        names = {str(key): value.get("name", "") if isinstance(value, dict) else str(value)
                 for key, value in augments.items()}
        names = {key: name for key, name in names.items() if name}
        if not names:
            raise ValueError("腾讯强化名称字典为空。")
        rarities = {str(key): value.get("rarity", "") for key, value in augments.items()
                    if isinstance(value, dict)}
        # Conservative matching with ambiguity margin. Color is diagnostic only:
        # an upstream metadata rarity discrepancy must not change official data.
        matcher = NameMatcher(names, threshold=84.0, min_margin=6.0)
        self.detector = AugmentDetector(matcher, Path(state_dir) / "calibration.json",
                                       ocr=ocr if ocr is not None else OCR(model_dir), rarities=rarities)
        self.detector.color_check = "log"
        self._last_full = -math.inf
        self._lock = threading.Lock()

    def reset(self, recalibrate: bool = False) -> None:
        with self._lock:
            self.detector.clear_tracking()
            if recalibrate:
                self.detector.reset_calibration()
            self._last_full = -math.inf

    def scan(self, frame: np.ndarray, origin=(0, 0)) -> Offer | None:
        if frame.size == 0 or frame.ndim != 3 or frame.shape[2] != 3:
            return None
        with self._lock:
            height, width = frame.shape[:2]
            win = Rect(origin[0], origin[1], width, height)
            self.detector.ensure_calibration(width, height)
            rect = self.detector.strip_rect(win)
            offer = None
            if rect and rect.width > 0 and rect.height > 0:
                x, y = rect.left-win.left, rect.top-win.top
                if x >= 0 and y >= 0 and rect.right <= win.right and rect.bottom <= win.bottom:
                    strip = frame[y:y+rect.height, x:x+rect.width]
                    offer = self.detector.check_strip(strip, win)
            if offer is not None:
                return offer
            # Let the caller start its short miss timer immediately. Running the
            # much slower layout search first keeps ratings on screen after pick.
            if self.detector.non_offer_screen or self.detector.confirming_disappearance:
                return None
            now = time.monotonic()
            if self.detector.layout_suspect and self.detector.try_other_count(width, height):
                return None
            # Full OCR is a geometry fallback, capped at one scan per 3 seconds.
            if now-self._last_full >= 3.0:
                self._last_full = now
                return self.detector.scan_full(frame, origin)
            return None
