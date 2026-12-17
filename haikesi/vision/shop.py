"""Detect the Chinese in-game shop from its tab row, using the shared OCR."""
from __future__ import annotations

import re
import time

import cv2
import numpy as np

from .ocr import OCR
from .window import Rect


_ALL = r"(?:全部|所有)(?:装备|物品|道具)"
_SETS = r"(?:配装方案|装备方案|出装方案|物品套装|装备套装|道具套装)"
_SIMPLIFY = str.maketrans("薦裝備", "荐装备")
# At least two distinct tabs in UI order. An isolated "推荐" can occur in
# tooltips, chat, or the assistant's own recommendations.
_TABS = re.compile(rf"推荐.{{0,5}}(?:{_ALL}|{_SETS})|{_ALL}.{{0,2}}{_SETS}")


def _panel(region, h):
    # First rule out ordinary map frames on a very small thumbnail.
    width = round(region.shape[1] * 160 / h)
    b, g, r = cv2.split(cv2.resize(region, (width, 96), interpolation=cv2.INTER_NEAREST))
    navy = (b <= 103) & (g <= 84) & (r <= 65) & (b >= r+5) & (g >= r)
    return cv2.boxFilter(navy.astype(np.uint8), cv2.CV_16U, (60, 20),
                         normalize=False, borderType=cv2.BORDER_CONSTANT)


def _tab_rows(region, support, h, left):
    """Find side-by-side labels above a broad dark blue panel, at HUD scale."""
    # Normalize only the search area. Read text from the original pixels.
    width = support.shape[1]
    area = cv2.resize(region, (5 * width, 480), interpolation=cv2.INTER_LINEAR)
    light = cv2.inRange(area, (44, 86, 90), (255, 255, 255))
    # Suppress map textures and health bars outside plausible panel rows.
    keep = (support[8:] >= 400).astype(np.uint8) * 255
    cv2.bitwise_and(light[:440], cv2.resize(keep, (5*width, 440), interpolation=cv2.INTER_NEAREST),
                    dst=light[:440])
    light[440:] = 0
    mask = cv2.dilate(light, np.ones((3, 7), np.uint8))
    # Tab captions can sit inside a closed gold frame.
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    labels = []
    for contour in contours:
        x, y, tw, th = cv2.boundingRect(contour)
        x, y, tw, th = x+3, y+1, tw-6, th-2
        if not (6 <= th <= 29 and 1.25 * th <= tw <= 7 * th and 18 <= y <= 398):
            continue
        density = cv2.countNonZero(light[y:y+th, x:x+tw]) / (th * tw)
        if .10 <= density <= .75:
            labels.append((x, y, tw, th))
    if len(labels) < 2 or len(labels) > 100:
        return []

    rows = []
    labels.sort()
    for i, first in enumerate(labels):
        x, y, tw, th = first
        if x > .64 * area.shape[1]:
            break
        group = [first]
        for other in labels[i+1:]:
            ox, oy, ow, oh = other
            gap = ox - group[-1][0] - group[-1][2]
            if gap > 150:
                break
            if (gap >= max(5, .45 * th) and abs(oy+oh/2 - y-th/2) <= max(3, .24*th)
                    and .68*th <= oh <= 1.45*th):
                group.append(other)
                if len(group) == 3:
                    break
        if len(group) < 2:
            continue
        end = group[-1][0] + group[-1][2]
        if not 78 <= end - x <= 475:
            continue
        # At least one four-character label, plus a second independent label.
        if not any(3 <= aw / ah <= 5.6 for _, _, aw, ah in group):
            continue
        count = support[(y + th // 2) // 5 + 8, (x + end) // 10]
        if count >= 690:
            rank = (len(group), -y, int(count))
            rows.append((rank, group))
    scale_x, scale_y = region.shape[1] / area.shape[1], h / 800
    return [[(left + round(x * scale_x), round(y * scale_y),
              left + round((x+tw) * scale_x), round((y+th) * scale_y))
             for x, y, tw, th in group] for _, group in sorted(rows, reverse=True)[:3]]


def _strip(frame, boxes):
    """Pack just two or three labels into one short recognition pass."""
    words = []
    for x0, y0, x1, y1 in boxes:
        # Keep adjacent active-tab underlines and panel borders out of the crop.
        margin = max(2, round((y1-y0) * .16))
        crop = frame[max(0, y0-margin):y1+margin, max(0, x0-margin):x1+margin]
        width = min(156, round(crop.shape[1] * 36 / crop.shape[0]))
        words.append(cv2.resize(crop, (width, 36), interpolation=cv2.INTER_CUBIC))
    return np.concatenate(words, axis=1)


def _key(strip):
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    return np.packbits(cv2.resize(gray, (150, 15)) > 94).tobytes()


class ShopDetector:
    """Single inference-thread owner. Never reads windows or persists frames."""

    def __init__(self):
        self._known = {}
        self._retry = 0.
        self._last = None

    def _remember(self, frame, boxes, key):
        self._last = (frame.shape, boxes, key)
        h, w = frame.shape[:2]
        # A row contains two or three consecutive tabs. Estimate HUD scale from
        # their centres, then look for the long gold rim above the captions.
        centers = [(x0+x1)/2 for x0, _, x1, _ in boxes]
        unit = min(1.6*h, max(.55*h, (centers[-1]-centers[0]) / (.165*(len(boxes)-1))))
        cy = (boxes[0][1]+boxes[0][3]) / 2
        y0 = max(0, int(cy-.085*unit))
        strip = frame[y0:boxes[0][1]]
        gold = cv2.inRange(strip, (15, 50, 72), (152, 212, 255))
        gold[strip[:,:,2] <= strip[:,:,0]] = 0
        edges = np.flatnonzero(np.count_nonzero(gold, axis=1) >= .62*unit)
        if len(edges):
            top = y0 + int(edges[0])
            xs = np.flatnonzero(gold[edges[0]])
            left, right = int(xs[0]), int(xs[-1])+1
        else:
            top = int(cy - .048*unit)
            # With two tabs the first caption may be missing.
            left = int(centers[0] - (.35 if len(boxes)==2 else .19)*unit)
            right = int(centers[0] + .94*unit)
        pad = max(3, round(.006*h))
        self._bounds = (max(0, left-pad), max(0, top-pad), min(w, right+pad),
                        min(h, round(cy+.75*unit)))
        return True

    def bounds(self, game: Rect) -> Rect | None:
        if self._last is None:
            return None
        h, w = self._last[0][:2]
        left, top, right, bottom = self._bounds
        return Rect(game.left + round(left*game.width/w), game.top + round(top*game.height/h),
                    round((right-left)*game.width/w), round((bottom-top)*game.height/h))

    def scan(self, frame: np.ndarray, ocr: OCR) -> bool:
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
                or frame.shape[2] != 3 or min(frame.shape[:2]) < 320):
            return False
        h, w = frame.shape[:2]
        if w < h // 2:
            return False
        left = max(0, w // 2 - h)
        region = frame[:round(.60 * h), left:w-left]
        support = _panel(region, h)
        if support.max() < 690:
            return False
        # Once a tab row is located, check that same spot cheaply, even as the
        # map animates around it. Never hold a positive result on a missing row.
        if self._last and self._last[0] == frame.shape:
            _, boxes, key = self._last
            cx = (boxes[0][0] + boxes[-1][2]) // 2 - left
            cy = (boxes[0][1] + boxes[0][3]) // 2
            if (support[int(cy * 160 / h)+8, int(cx * 160 / h)] >= 690
                    and _key(_strip(frame, boxes)) == key):
                return True
        pending = None
        for boxes in _tab_rows(region, support, h, left):
            strip = _strip(frame, boxes)
            key = _key(strip)
            if key in self._known:
                if self._known[key]:
                    return self._remember(frame, boxes, key)
            elif pending is None:
                pending = (key, strip, boxes)
        now = time.monotonic()
        if pending is None or now < self._retry:
            return False
        key, strip, boxes = pending
        # One small rec-only call at most. No detection model or full-frame OCR.
        text, score = ocr.recognize(strip)
        text = re.sub(r"[^\u4e00-\u9fff]", "", text).translate(_SIMPLIFY)
        found = bool(score >= .72 and _TABS.search(text))
        if len(self._known) >= 24:
            del self._known[next(iter(self._known))]
        self._known[key] = found
        if found:
            self._remember(frame, boxes, key)
        self._retry = 0 if found else now + .18
        return found
