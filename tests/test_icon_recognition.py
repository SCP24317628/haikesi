"""Offline replay with the shipped Tencent art, no screen capture or network."""
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from haikesi.data import DataStore
from haikesi.recognition import RecognitionEngine, VisualGuard
from haikesi.vision.detector import Calibration, Offer
from haikesi.vision.icon_matcher import IconMatcher

RESOURCES = Path(__file__).resolve().parents[1] / "resources"
STORE = DataStore(RESOURCES / "tencent", RESOURCES / "tencent")
AUGMENTS = STORE.augments()


def scene(aid="1388", size=(1920, 1080), *, column=1, count=3, scale=.14, dx=0, dy=0):
    width, height = size
    frame = np.full((height, width, 3), (36, 29, 21), np.uint8)
    if aid:
        # Composite the actual PNG, so transparent pixels and antialiased
        # edges are handled independently of the matcher.
        path = STORE.icon_path(AUGMENTS[aid]["icon"])
        source = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        side = round(height * scale)
        art = cv2.resize(source, (side, side))
        alpha = art[:, :, 3:4].astype(np.float32)/255
        center = width/2 + (column-(count-1)/2)*height*.342
        left = round(center + dx - side/2)
        top = round(.29*height + dy - side/2)
        crop = frame[top:top+side, left:left+side]
        crop[:] = art[:, :, :3] * alpha + crop * (1-alpha)
    return frame


def engine(tmp_path, ids=("1058", None, "1077"), size=(1920, 1080)):
    ocr = Mock()
    ocr.recognize.side_effect = [(AUGMENTS[aid]["name"], .99) if aid else ("", .0) for aid in ids] + [("", 0)]*10
    ocr.detect.return_value = []
    ocr.detect_prioritized = None
    engine = RecognitionEngine(AUGMENTS, RESOURCES / "models", tmp_path, ocr=ocr)
    engine.detector.calibration = Calibration.default(*size, count=len(ids))
    return engine


@pytest.mark.parametrize("size,scale,count", [
    ((1280, 720), .12, 3), ((1920, 1080), .14, 3),
    ((2560, 1440), .15, 4), ((3440, 1440), .14, 3), ((3840, 2160), .15, 4)])
def test_icon_only_fills_one_blank_after_rechecking_current_art(size, scale, count, tmp_path):
    ids = ["1058", None, "1077", "1048"][:count]
    reader = engine(tmp_path, ids, size)
    frame = scene(size=size, count=count, scale=scale, dx=-2, dy=2)
    origin = (-size[0], -40)
    guard = VisualGuard()
    first = reader.scan(frame, origin)
    assert first.slots == ids and not any(first.icon_columns)
    guard.arm(frame, first, origin)
    assert guard.changed(frame, origin)[1]
    offer = reader.scan(frame, origin)
    assert offer.slots == ["1058", "1388", "1077", "1048"][:count]
    assert offer.icon_columns == (False, True, False, False)[:count]
    assert offer.texts[1] == "" and reader.detector._stable.slots == ids
    guard.arm(frame, offer, origin)
    assert guard.unchanged(frame, origin)
    blank = scene(None, size)
    assert guard.changed(blank, origin) == offer.icon_columns
    cleared = reader.scan(blank, origin)
    assert cleared.slots == ids and not any(cleared.icon_columns)
    assert reader.scan(frame, origin).slots == ids


@pytest.mark.parametrize("aid,column", [
    ("3170", 1), ("1103", 1),  # Multiple IDs for the same URL.
    ("1344", 1), ("1001", 1),  # Different URLs, indistinguishable silhouettes.
    ("1058", 1), ("1388", 2), (None, 1)])  # Duplicate card, wrong column, no art.
def test_shared_duplicate_or_other_column_never_fills(aid, column, tmp_path):
    reader = engine(tmp_path)
    frame = scene(aid, column=column)
    for _ in range(3):
        offer = reader.scan(frame)
        assert offer.slots == ["1058", None, "1077"] and not any(offer.icon_columns)


def test_cached_text_wins_and_can_replace_art(tmp_path, monkeypatch):
    now = [100.]
    monkeypatch.setattr("haikesi.recognition.time.monotonic", lambda: now[0])
    reader = engine(tmp_path)
    frame = scene()
    reader.scan(frame)
    assert reader.scan(frame).icon_columns[1]
    reader.detector.ocr.recognize.side_effect = [("珠光护手", .98)] * 2
    now[0] += .4
    pending = reader.scan(frame)
    assert pending.pending_columns[1] and not any(pending.icon_columns)
    confirmed = reader.scan(frame)
    assert confirmed.slots == ["1058", "1048", "1077"] and not any(confirmed.icon_columns)
    assert reader.scan(frame).slots == confirmed.slots


def test_timeout_is_scoped_to_one_row_and_retries_continue(tmp_path, monkeypatch):
    now = [10.]
    monkeypatch.setattr("haikesi.recognition.time.monotonic", lambda: now[0])
    reader = engine(tmp_path)
    frame = scene(None)
    assert not any(reader.scan(frame).timed_out)
    now[0] += 1.99
    assert not any(reader.scan(frame).timed_out)
    now[0] += .02
    assert reader.scan(frame).timed_out == (False, True, False)
    now[0] += .4
    reader.detector.ocr.recognize.side_effect = [("珠光护手", .98)] * 2
    assert reader.scan(frame).pending_columns[1]
    recovered = reader.scan(frame)
    assert recovered.slots[1] == "1048" and not any(recovered.timed_out)
    reader.reset()
    reader.detector.ocr.recognize.side_effect = [("珠光护手", .99), ("秘术冲拳", .99), ("", 0)]
    assert not any(reader.scan(frame).timed_out)


def test_low_quality_crops_and_missing_resources_are_harmless(tmp_path):
    matcher = IconMatcher(AUGMENTS, RESOURCES / "tencent")
    noise = np.random.default_rng(47).integers(0, 130, size=(192, 192, 3), dtype=np.uint8)
    noise[40:130, 50:125] += 95
    assert matcher.match(noise) is None
    assert IconMatcher(AUGMENTS, tmp_path).match(noise) is None


def test_pending_uncertain_and_non_card_rows_never_use_art(tmp_path):
    reader = engine(tmp_path)
    frame = scene()
    offer = reader.scan(frame)
    reader._icons.match = Mock(side_effect=AssertionError("unsafe art lookup"))
    for bad in (replace(offer, pending_columns=(True, False, False)),
                replace(offer, group_changed=True), replace(offer, slots=["1058", None, None]),
                replace(offer, boxes=[None]*3), replace(offer, texts=["秘术冲拳", "", "其他文字"]),
                replace(offer, slots=["1058", None, "1058"])):
        assert reader._complete(bad, frame, (0, 0)) is bad


def test_legacy_offer_masks_are_sized_to_the_row():
    assert Offer([None]*4, [""]*4, [0]*4, [None]*4).icon_columns == (False,)*4
    assert Offer([None]*3, [""]*3, [0]*3, [None]*3).timed_out == (False,)*3


def test_ocr_and_icon_joint_replay_then_shop(tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    from test_shop_detector import panel
    from haikesi.vision.ocr import OCR
    from haikesi.vision.shop import ShopDetector
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if not font_path.is_file():
        pytest.skip("Chinese font required for this generated image")
    frame = Image.fromarray(scene()[:, :, ::-1])
    draw = ImageDraw.Draw(frame)
    font = ImageFont.truetype(str(font_path), 30)
    for x, title in ((590, "秘术冲拳"), (1330, "灵魂虹吸")):
        draw.text((x, 443), title, fill="white", anchor="mm", font=font)
    ocr = OCR(RESOURCES / "models")
    reader = RecognitionEngine(AUGMENTS, RESOURCES / "models", tmp_path, ocr=ocr)
    frame = np.asarray(frame)[:, :, ::-1].copy()
    assert reader.scan(frame).slots == ["1058", None, "1077"]
    offer = reader.scan(frame)
    assert offer.slots == ["1058", "1388", "1077"] and offer.icon_columns == (False, True, False)
    shop = panel()
    assert ShopDetector().scan(shop, ocr)
    assert reader.scan(shop) is None


def test_intermittent_unconfirmed_title_does_not_block_timeout(tmp_path, monkeypatch):
    now = [0.]
    monkeypatch.setattr("haikesi.recognition.time.monotonic", lambda: now[0])
    reader = engine(tmp_path)
    frame = scene(None)
    assert reader.scan(frame).slots[1] is None
    reader.detector.ocr.recognize.side_effect = [("珠光护手", .99), ("", 0), ("", 0)]
    now[0] = .4
    assert reader.scan(frame).pending_columns[1]
    now[0] = .5
    assert not any(reader.scan(frame).pending_columns)
    now[0] = 2.1
    assert reader.scan(frame).timed_out[1]


def test_invalid_frame_and_new_art_require_fresh_confirmation(tmp_path):
    reader = engine(tmp_path)
    frame = scene()
    assert reader.scan(frame).slots[1] is None
    assert reader.scan(frame).slots[1] == "1388"
    new = scene("1048")
    assert reader.scan(new).slots[1] is None
    assert reader.scan(new).slots[1] == "1048"
    assert reader.scan(np.empty((0, 0, 3), np.uint8)) is None
    assert reader.scan(new).slots[1] is None


def test_unreadable_reroll_masks_old_text_before_confirmation(tmp_path):
    reader = engine(tmp_path, ("1058", "1048", "1077"))
    frame = scene(None)
    assert reader.scan(frame).slots[1] == "1048"
    x0, y0, x1, y1 = reader.detector.calibration.pixel_boxes(1920, 1080)[1]
    frame[y0:y1, x0:x1] = 90
    pending = reader.scan(frame)
    assert pending.pending_columns == (False, True, False)
    assert reader.scan(frame).slots == ["1058", None, "1077"]


def test_timeout_does_not_cross_row_changes_or_disappearance(tmp_path, monkeypatch):
    now = [10.]
    monkeypatch.setattr("haikesi.recognition.time.monotonic", lambda: now[0])
    reader = engine(tmp_path)
    frame = scene(None)
    first = reader.scan(frame)
    second = replace(first, slots=["1048", None, "1077"], texts=["珠光护手", "", "灵魂虹吸"])
    monkeypatch.setattr(reader.detector, "check_strip", Mock(side_effect=[second, second, None, second]))
    monkeypatch.setattr(reader.detector, "scan_full", Mock(return_value=None))
    now[0] += 2.1
    assert not any(reader.scan(frame).timed_out)
    now[0] += 2.1
    assert reader.scan(frame).timed_out[1]
    assert reader.scan(frame) is None
    assert not any(reader.scan(frame).timed_out)
