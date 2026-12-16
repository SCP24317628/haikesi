"""Local-only OCR orchestration and independent stale-result guards.

Detector/capture algorithms are adapted from AramHex (MIT). Only algorithms
are reused; the caller supplies Tencent's current augment dictionary.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .vision.detector import AugmentDetector, Offer, fingerprint, fp_changed
from .vision.icon_matcher import IconMatcher, card_row, icon_crop, icon_fingerprint
from .pentakill import SKILL_KEYS
from .vision.skill_titles import OfferMatcher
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
    Title cache hits never clear revoked columns. Card animation alone does
    not revoke confirmed text. Art-only results require the icon to remain
    visible and unchanged between the source and displayed frame. Invalid crops
    and geometry changes revoke immediately, while persistent OCR misses are
    expired by VisionLoop within 350 ms.
    """
    def __init__(self):
        self.clear()

    def clear(self) -> None:
        self.boxes: tuple = ()
        self.fingerprints: tuple = ()
        self.icons: tuple = ()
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
        if (offer.observation == self.observation and self.boxes
                and not any(offer.icon_columns) and not any(icon is not None for icon in self.icons)):
            return
        self.boxes = tuple(offer.boxes)
        self.origin, self.shape = tuple(origin), frame.shape[:2]
        crops = [self._crop(frame, box, origin) for box in self.boxes]
        self.fingerprints = tuple(None if crop is None else fingerprint(crop) for crop in crops)
        # An art-only result is revalidated even on a title-cache hit.
        self.icons = tuple(icon_fingerprint(frame, box, origin) if used else None
                           for used, box in zip(offer.icon_columns, self.boxes))
        self.revoked = tuple(bool(pending or aid is None or fp is None or offer.group_changed
                                  or (offer.icon_columns[i] and self.icons[i] is None))
                             for i, (pending, aid, fp) in enumerate(zip(
                                 offer.pending_columns, offer.slots, self.fingerprints)))
        self.observation = offer.observation

    def changed(self, frame: np.ndarray, origin=(0, 0), *, now=None) -> tuple[bool, ...]:
        now = time.monotonic() if now is None else now
        if tuple(origin) != self.origin or frame.shape[:2] != self.shape:
            self.revoked = (True,) * len(self.boxes)
            return self.revoked
        updated = []
        for old, box, already, icon in zip(self.fingerprints, self.boxes, self.revoked, self.icons):
            crop = self._crop(frame, box, origin)
            revoked = already or crop is None or old is None
            if icon is not None and not revoked:
                current = icon_fingerprint(frame, box, origin)
                revoked = (current is None or float(icon @ current) < .96
                           or fp_changed(old, fingerprint(crop)))
            updated.append(revoked)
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
        self._names = names
        self._hero_id = None
        matcher = OfferMatcher(names)
        self.detector = AugmentDetector(matcher, Path(state_dir) / "calibration.json",
                                       ocr=ocr if ocr is not None else OCR(model_dir), rarities=rarities)
        self.detector.color_check = "log"
        self._icons = IconMatcher(augments, Path(model_dir).parent / "tencent")
        self._clear_partial()
        self._last_full = -math.inf
        self._lock = threading.Lock()

    def reset(self, recalibrate: bool = False, *, hero_id=None) -> None:
        with self._lock:
            self._clear_partial()
            self.detector.clear_tracking()
            if hero_id != self._hero_id:
                self.detector.set_matcher(OfferMatcher(self._names, hero_id))
                self._hero_id = hero_id
            if recalibrate:
                self.detector.reset_calibration()
            self._last_full = -math.inf

    def _clear_partial(self):
        self._partial_key = None
        self._missing_since = None
        self._icon_candidate = None

    def _complete(self, offer: Offer | None, frame, origin) -> Offer | None:
        # Never put art into the title cache. Missing titles continue their
        # normal OCR retries, including while an icon or timeout is displayed.
        if (offer is None or offer.group_changed or len(offer.slots) not in (3, 4)
                or any(aid in SKILL_KEYS for aid in offer.slots)
                or offer.slots.count(None) != 1 or len(set(offer.slots)) != len(offer.slots)
                or any(pending and aid for pending, aid in zip(offer.pending_columns, offer.slots))):
            self._clear_partial()
            return offer
        now = time.monotonic()
        key = (frame.shape, tuple(origin), offer.key(), tuple(offer.boxes))
        if key != self._partial_key:
            self._clear_partial()
            self._partial_key = key
        i = offer.slots.index(None)
        mask = tuple(j == i for j in range(len(offer.slots)))
        hit = None
        # Require calibrated strip geometry and distinct exact text anchors.
        # The full-image search can return an inferred column with no box.
        matcher = self.detector.matcher
        if (offer.padded and not any(offer.pending_columns) and card_row(frame, offer.boxes, origin)
                and all(matcher.exact(offer.texts[j]) == aid
                        for j, aid in enumerate(offer.slots) if aid)
                and not self.detector.non_offer_screen):
            hit = self._icons.match(icon_crop(frame, offer.boxes[i], origin))
        aid = hit[0] if hit and hit[0] not in offer.slots else None
        confirmed = aid and aid == self._icon_candidate
        self._icon_candidate = aid
        if confirmed:
            self._missing_since = None
            slots, scores = offer.slots.copy(), offer.scores.copy()
            slots[i], scores[i] = aid, hit[1] * 100
            return replace(offer, slots=slots, scores=scores, icon_columns=mask)
        if self._missing_since is None:
            self._missing_since = now
        if now - self._missing_since >= 2.0:
            return replace(offer, timed_out=mask)
        return offer

    def scan(self, frame: np.ndarray, origin=(0, 0)) -> Offer | None:
        with self._lock:
            if frame.size == 0 or frame.ndim != 3 or frame.shape[2] != 3:
                self._clear_partial()
                return None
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
                return self._complete(offer, frame, origin)
            # Let the caller start its short miss timer immediately. Running the
            # much slower layout search first keeps ratings on screen after pick.
            if self.detector.non_offer_screen or self.detector.confirming_disappearance:
                self._clear_partial()
                return None
            now = time.monotonic()
            if self.detector.layout_suspect and self.detector.try_other_count(width, height):
                self._clear_partial()
                return None
            # Full OCR is a geometry fallback, capped at one scan per 3 seconds.
            if now-self._last_full >= 3.0:
                self._last_full = now
                offer = self.detector.scan_full(frame, origin)
            return self._complete(offer, frame, origin)
