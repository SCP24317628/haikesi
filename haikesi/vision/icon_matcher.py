"""Local Tencent augment icon matching, independent of title OCR and its cache."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from ..data import DataStore, GTIMG


def card_row(frame, boxes, origin) -> bool:
    """Art lookup needs a whole, centered row near the game title line."""
    h, w = frame.shape[:2]
    if len(boxes) not in (3, 4) or not all(boxes):
        return False
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        expected = w/2 + (i-(len(boxes)-1)/2)*.342*h
        if (abs((x0+x1)/2 - origin[0] - expected) > .04*h
                or abs((y0+y1)/2 - origin[1] - .41*h) > .045*h):
            return False
    return True


def icon_crop(frame: np.ndarray, box, origin=(0, 0)) -> np.ndarray | None:
    """Crop only the artwork over this title, in client coordinates."""
    if box is None or frame.dtype != np.uint8:
        return None
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = box
    cx = round((x0+x1)/2 - origin[0])
    cy = round((y0+y1)/2 - origin[1] - .12*h)
    half = round(.105*h)
    if half < 32 or cx < half or cy < half or cx+half > w or cy+half > h:
        return None
    return frame[cy-half:cy+half, cx-half:cx+half]


def icon_fingerprint(frame, box, origin):
    crop = icon_crop(frame, box, origin)
    if crop is None:
        return None
    pixels = cv2.resize(crop, (32, 32), interpolation=cv2.INTER_AREA).max(axis=2)
    return _normalize(pixels[None])[0]


def _normalize(rows: np.ndarray) -> np.ndarray:
    rows = rows.reshape(len(rows), -1).astype(np.float32)
    rows -= rows.mean(axis=1, keepdims=True)
    rows /= np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-5)
    return rows


class IconMatcher:
    """Compare silhouette and faint outer decorations, keeping shared art as vetoes."""

    def __init__(self, augments: dict, root: Path):
        self._root = root
        self._urls = {str(k): v["icon"] for k, v in augments.items() if isinstance(v, dict)
                      and v.get("name") and isinstance(v.get("icon"), str)
                      and v["icon"].startswith(GTIMG + "/rune/")}
        self._ids: list[str | None] = []
        self._templates = None

    def _load(self):
        # Reuse the manifest, URL-derived path and SHA-256 validation. No fetches.
        store = DataStore(self._root, self._root)
        owners = {}
        for aid, url in self._urls.items():
            owners.setdefault(url, set()).add(aid)
        # A partial or updated dictionary must not make shared artwork unique.
        expected = set()
        for aid, row in store.augments().items():
            url = row.get("icon") if isinstance(row, dict) else None
            if isinstance(url, str) and url.startswith(GTIMG + "/rune/"):
                expected.add(url)
                owners.setdefault(url, set()).add(aid)
        refs = []
        # Missing/corrupt bundled templates could turn a near tie into a
        # confident false positive. Never rank against a partial local index.
        for url in sorted(expected):
            aids = owners[url]
            try:
                path = store.icon_path(url)
                if path is None:
                    continue
                image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
                if image is None or image.ndim != 3 or image.shape[2] != 4:
                    continue
                # Tencent's white glyphs use the alpha plane for the design.
                # Sublinear contrast preserves the fainter distinguishing strokes.
                signal = image[:, :, 3].astype(np.float32) * image[:, :, :3].max(axis=2) / 255
                refs.append(cv2.resize(signal, (24, 24), interpolation=cv2.INTER_AREA))
                aid = next(iter(aids))
                self._ids.append(aid if len(aids) == 1 and self._urls.get(aid) == url else None)
            except (OSError, ValueError, cv2.error):
                continue
        if refs and len(refs) == len(expected):
            self._templates = _normalize(np.sqrt(refs))
        else:
            self._ids.clear()
            self._templates = np.empty((0, 576), np.float32)

    def match(self, crop: np.ndarray | None) -> tuple[str, float] | None:
        if crop is None or not self._urls:
            return None
        # Reject flat backgrounds and dim transition frames before loading assets.
        image = cv2.resize(crop, (128, 128), interpolation=cv2.INTER_AREA).max(axis=2)
        base = np.median(image)
        if base > 110 or np.count_nonzero(image >= base+75) < 120:
            return None
        if self._templates is None:
            self._load()
        if len(self._ids) < 2:
            return None
        signal = np.maximum(image.astype(np.float32) - float(base), 0)
        # A small translation search handles title calibration errors without
        # touching neighbouring columns. Widths are ~0.10–0.17 of client height.
        windows = []
        for side in range(60, 105, 5):
            for y in range(64-9, 64+10, 3):
                for x in range(64-6, 64+7, 3):
                    top, left = y-side//2, x-side//2
                    windows.append(cv2.resize(signal[top:top+side, left:left+side], (24, 24),
                                              interpolation=cv2.INTER_AREA))
        queries = _normalize(np.sqrt(windows))
        scores = (queries @ self._templates.T).max(axis=0)
        second, first = np.argsort(scores)[-2:]
        aid = self._ids[first]
        if aid is None or scores[first] < .91 or scores[first]-scores[second] < .055:
            return None
        return aid, float(scores[first])
