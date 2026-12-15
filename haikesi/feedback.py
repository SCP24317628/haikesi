"""Save only verified title strips when a user explicitly requests feedback."""
from __future__ import annotations

import json
import time
import zipfile

import cv2

from . import __version__
from .vision.icon_matcher import card_row


def save_titles(directory, frame, origin, offer):
    if (not offer or offer.group_changed or offer.matched() < 2
            or not card_row(frame, offer.boxes, origin) or len(offer.boxes) != len(offer.slots)):
        return False
    h, w = frame.shape[:2]
    images = []
    for x0, y0, x1, y1 in offer.boxes:
        x0, y0 = x0 - origin[0], y0 - origin[1]
        x1, y1 = x1 - origin[0], y1 - origin[1]
        if not (0 <= x0 < x1 <= w and .30*h <= y0 < y1 <= .52*h
                and x1-x0 <= .34*h and y1-y0 <= .12*h):
            return False
        ok, image = cv2.imencode(".png", frame[y0:y1, x0:x1])
        if not ok:
            return False
        images.append(image.tobytes())
    folder = directory / "feedback"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or folder.is_junction():
        return False
    ids = [aid if isinstance(aid, str) and aid.isascii() and aid.isdigit() and not pending else None
           for aid, pending in zip(offer.slots, offer.pending_columns)]
    with zipfile.ZipFile(folder / f"cards-{time.time_ns()}.zip", "x") as archive:
        archive.writestr("result.json", json.dumps({"version": __version__, "ids": ids}))
        for i, image in enumerate(images, 1):
            archive.writestr(f"title-{i}.png", image)
    return True
