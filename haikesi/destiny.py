"""Short-lived evidence for a Destiny purchase hint, never a journal entry."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .vision.detector import fingerprint
from .vision.icon_matcher import card_row


DESTINY = "3081"


@dataclass(frozen=True)
class Card:
    group: tuple
    x: int
    y: int
    height: int

    def inside(self, position):
        # The title is near 41% of the client height. Exclude the gaps, the
        # bottom reroll controls and the edges of adjacent cards.
        dx, dy = position[0] - self.x, position[1] - self.y
        return abs(dx) <= .127 * self.height and -.185 * self.height <= dy <= .18 * self.height


class DestinyFrames:
    """Runs on the capture thread. Only small title fingerprints survive a frame."""
    def __init__(self, signal):
        self.signal = signal
        self.previous = None

    def clear(self):
        if self.previous:
            ctx, _, _ = self.previous
            self.previous = None
            self.signal.emit((ctx, None, False))

    @staticmethod
    def _titles(frame, boxes, origin):
        ox, oy = origin
        return [fingerprint(frame[t-oy:b-oy, l-ox:r-ox]) for l, t, r, b in boxes]

    def observe(self, ctx, frame, offer, revoked=()):
        # A validated shop frame also counts as the old row having disappeared.
        # A masked/replaced card, a gap in capture or a different row never does.
        ox, oy, w, h = ctx.geometry
        origin = ox, oy
        if offer is not None:
            ids = tuple(offer.slots)
            if (DESTINY not in ids or not all(ids) or len(set(ids)) != len(ids)
                    or offer.group_changed or any(offer.pending_columns) or any(offer.timed_out)
                    or any(revoked) or len(offer.boxes) != len(ids)
                    or not card_row(frame, offer.boxes, origin)
                    or not all(ox <= l < r <= ox+w and oy <= t < b <= oy+h
                               for l, t, r, b in offer.boxes)):
                self.clear()
                return
            boxes = tuple(offer.boxes)
            i = ids.index(DESTINY)
            l, t, r, b = boxes[i]
            card = Card(ids, (l+r)//2, (t+b)//2, ctx.geometry[3])
            self.previous = ctx, boxes, self._titles(frame, boxes, origin)
            self.signal.emit((ctx, card, False))
        elif self.previous:
            old, boxes, prints = self.previous
            if old.identity() != ctx.identity() or ctx.captured_at - old.captured_at > 2:
                self.clear()
                return
            current = self._titles(frame, boxes, origin)
            # A failed OCR read alone is not proof that every card closed.
            gone = all(np.mean(np.abs(a-b)) > 7 for a, b in zip(prints, current))
            # Permit an intermediate fade, but never count it as a closed row.
            self.signal.emit((ctx, None, True if gone else None))


class DestinyClick:
    """GUI thread. Require a fresh row, a click within one card and sustained closure."""
    def __init__(self):
        self.clear()

    def clear(self):
        self.card = self.identity = self.button = None
        self.seen = self.pressed = self.released = self.missing = None
        self.stable = False

    def frame(self, ctx, card, gone):
        at = ctx.captured_at
        if ctx.identity() != self.identity or (self.seen is not None and at - self.seen > 2):
            self.clear()
        if card:
            if card != self.card or self.missing is not None or at - self.seen > .55:
                self.clear()
                self.identity, self.card = ctx.identity(), card
            elif at > self.seen:
                self.stable = True
            self.seen = at
        elif gone is False or self.pressed is None:
            self.clear()
        elif gone is None:
            self.missing = None
        elif self.released is not None and at > self.released:
            if self.missing is None:
                if at - self.released > 1:
                    self.clear()
                    return False
                self.missing = at
            elif at - self.missing >= .40:
                self.clear()
                return True
        return False

    def sample(self, now, down, position):
        if not self.card:
            return
        if (self.pressed is None and now - self.seen > .55
                or self.pressed is not None and self.released is None and now - self.pressed > .65
                or self.released is not None and now - self.released > 1.8):
            self.clear()
            return
        if down and self.button is False:
            if self.released is not None:
                # A second card click supersedes the first one.
                self.clear()
                return
            if self.stable and self.card.inside(position):
                self.pressed = now
        elif self.button and self.pressed is not None and self.released is None:
            if not self.card.inside(position):
                self.clear()
                return
            if not down:
                self.released = now
        self.button = down
