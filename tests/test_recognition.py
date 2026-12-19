"""Synthetic safety and offline OCR checks; not real-game accuracy acceptance."""
from dataclasses import replace
from pathlib import Path
import socket

import numpy as np
import pytest

from haikesi.recognition import FrameContext, ResultGate, VisualGuard, RecognitionEngine
from haikesi.vision.capture import mask_drawn
from haikesi.vision.detector import AugmentDetector, Calibration, Offer, _title_confident
from haikesi.vision.matcher import NameMatcher
from haikesi.vision.ocr import OCR
from haikesi.vision.window import Rect


def context(**changes):
    values = dict(session_id="match-1", hwnd=123, geometry=(-1920, 0, 1920, 1080),
                  hero_id="157", captured_at=100.0)
    values.update(changes)
    return FrameContext(**values)


@pytest.mark.parametrize("changes", [
    {"session_id": "match-0"}, {"hwnd": 124}, {"hero_id": "1"},
    {"geometry": (0, 0, 1920, 1080)}, {"layout_version": 2},
    {"captured_at": 97}, {"captured_at": 102}, {"captured_at": float("nan")},
])
def test_reject_stale_result(changes):
    gate = ResultGate()
    gate.set_context(context())
    assert not gate.accept(context(**changes), now=101)


def test_gate_background_and_out_of_order():
    gate = ResultGate()
    gate.set_context(context())
    assert gate.accept(context(captured_at=100.8), now=101)
    assert not gate.accept(context(captured_at=100.5), now=101)
    gate.clear()
    assert not gate.accept(context(captured_at=100.9), now=101)


def scene(count=3):
    frame = np.zeros((180, 480, 3), np.uint8)
    boxes = [(10+110*i, 50, 100+110*i, 90) for i in range(count)]
    for i, (x0, y0, x1, y1) in enumerate(boxes):
        frame[y0:y1, x0:x1] = 60 + i*30
    return frame, Offer([str(i) for i in range(count)], [""]*count, [100.0]*count,
                        boxes, observation=1)


@pytest.mark.parametrize("count", [3, 4])
def test_visual_guard_does_not_treat_card_animation_as_identity_change(count):
    frame, offer = scene(count)
    guard = VisualGuard()
    guard.arm(frame, offer)
    changed = frame.copy()
    changed[50:90, 120:210] = 250
    expected = (False,) * count
    assert guard.changed(changed) == expected
    assert guard.changed(frame) == expected
    guard.arm(frame, replace(offer, source="cache"))
    assert guard.changed(frame) == expected
    guard.arm(frame, replace(offer, observation=2))
    assert guard.unchanged(frame)


def test_visual_guard_leaves_blank_frame_to_capture_validator_but_honors_pending_and_geometry():
    frame, offer = scene()
    guard = VisualGuard()
    guard.arm(frame, offer)
    # Whole-frame blank detection happens before this guard in VisionLoop.
    assert not any(guard.changed(np.zeros_like(frame)))
    guard.arm(frame, replace(offer, observation=2, pending_columns=(False, True, False)))
    assert guard.changed(frame) == (False, True, False)
    assert all(guard.changed(frame, origin=(-10, 0)))


def test_visual_guard_ignores_short_and_sustained_card_animation():
    frame, offer = scene()
    guard = VisualGuard()
    guard.arm(frame, offer)
    highlight = frame.copy()
    highlight[50:90, 120:210] += 5
    for tick in range(50):
        assert not any(guard.changed(highlight if tick % 2 else frame, now=100 + tick / 10))
    assert not any(guard.changed(frame, now=105))
    assert not any(guard.changed(highlight, now=106))
    assert not any(guard.changed(highlight, now=110))


def test_visual_guard_duplicate_frame_time_does_not_change_identity():
    frame, offer = scene()
    guard = VisualGuard()
    guard.arm(frame, offer)
    highlight = frame.copy()
    highlight[50:90, 120:210] += 5
    for _ in range(10):
        assert not any(guard.changed(highlight, now=100))


def test_capture_masks_physical_negative_coordinates():
    frame = np.ones((200, 300, 3), np.uint8)
    assert mask_drawn(frame, Rect(-300, -200, 300, 200), [Rect(-150, -100, 200, 200)]) == 1
    assert frame[100:, 150:].sum() == 0
    assert frame[:100].sum() > 0


@pytest.mark.parametrize("count", [3, 4])
@pytest.mark.parametrize("size", [(1920, 1080), (2560, 1440), (3840, 2160)])
def test_default_three_and_four_card_geometry(count, size):
    calibration = Calibration.default(*size, count=count)
    assert calibration.valid()
    assert len(calibration.pixel_boxes(*size)) == count


def test_single_column_reroll_keeps_old_identity_pending_then_confirms():
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳", "b": "珠光护手", "c": "魔法飞弹", "d": "战争交响乐"}))
    _, offer = scene()
    initial = replace(offer, slots=["a", "b", "c"])
    assert detector._stabilize(initial, [True]*3).slots == ["a", "b", "c"]
    changed = replace(initial, slots=["d", "b", "c"], observation=2)
    pending = detector._stabilize(changed, [True, False, False])
    assert pending.slots[0] == "a" and pending.pending_columns[0]
    confirmed = detector._stabilize(replace(changed, observation=3), [True, False, False])
    assert confirmed.slots[0] == "d" and not confirmed.pending_columns[0]


def test_whole_group_reroll_never_publishes_mixed_group():
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳"}))
    _, initial = scene()
    detector._stabilize(initial, [True]*3)
    new = replace(initial, slots=["3", "4", "5"], observation=2)
    pending = detector._stabilize(new, [True]*3)
    assert pending.group_changed
    confirmed = detector._stabilize(replace(new, observation=3), [True]*3)
    assert not confirmed.group_changed and confirmed.slots == ["3", "4", "5"]


def test_missing_model_fails_before_dependency_initialization(tmp_path):
    with pytest.raises(FileNotFoundError, match="模型缺失"):
        OCR(tmp_path)


def test_low_confidence_exact_name_cannot_publish():
    class LowConfidence:
        def recognize(self, image):
            return "秘术冲拳", .2
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳"}), ocr=LowConfidence())
    detector.ensure_calibration(1920, 1080)
    window = Rect(0, 0, 1920, 1080)
    region = detector.strip_rect(window)
    assert detector.check_strip(np.full((region.height, region.width, 3), 150, np.uint8), window) is None


@pytest.mark.parametrize("text,confidence,expected", [
    ("邦！", .78, True),   # short exact title, normal OCR confidence is often below .80
    ("邦!", .72, True),    # punctuation is normalized before the exact lookup
    ("邦！", .719, False),
    ("邦x", .78, False),   # one-character exception never enables fuzzy matching
    ("秘术冲拳", .79, False),
])
def test_short_exact_title_has_narrow_confidence_exception(text, confidence, expected):
    matcher = NameMatcher({"2111": "邦！", "a": "秘术冲拳"})
    assert _title_confident(matcher, text, confidence) is expected


def test_bang_augment_is_published_from_calibrated_strip_at_lower_confidence():
    from unittest.mock import Mock
    ocr = Mock()
    ocr.recognize.side_effect = [("秘术冲拳", .99), ("珠光护手", .99), ("邦！", .78)]
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳", "b": "珠光护手", "2111": "邦！"}), ocr=ocr)
    detector.ensure_calibration(2560, 1440)
    window = Rect(0, 0, 2560, 1440)
    region = detector.strip_rect(window)
    strip = np.full((region.height, region.width, 3), 25, np.uint8)
    offer = detector.check_strip(strip, window)
    assert offer is not None and offer.slots == ["a", "b", "2111"]


def test_incomplete_still_strip_retries_only_missing_title_then_confirms(monkeypatch):
    from unittest.mock import Mock
    now = [100.]
    monkeypatch.setattr("haikesi.vision.detector.time.monotonic", lambda: now[0])
    ocr = Mock()
    ocr.recognize.side_effect = [("秘术冲拳", .99), ("", 0), ("魔法飞弹", .99),
                                 ("珠光护手", .98), ("珠光护手", .99)]
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳", "b": "珠光护手", "c": "魔法飞弹"}), ocr=ocr)
    detector.ensure_calibration(2560, 1440)
    window = Rect(0, 0, 2560, 1440)
    region = detector.strip_rect(window)
    strip = np.full((region.height, region.width, 3), 25, np.uint8)
    assert detector.check_strip(strip, window).slots == ["a", None, "c"]
    now[0] += .2
    assert detector.check_strip(strip, window).source == "cache"
    assert ocr.recognize.call_count == 3
    now[0] += .11
    assert detector.check_strip(strip, window).pending_columns == (False, True, False)
    now[0] += .1
    assert detector.check_strip(strip, window).slots == ["a", "b", "c"]
    assert ocr.recognize.call_count == 5


def test_empty_ocr_cache_expires_on_a_still_row(monkeypatch):
    from unittest.mock import Mock
    now = [100.]
    monkeypatch.setattr("haikesi.vision.detector.time.monotonic", lambda: now[0])
    ocr = Mock()
    ocr.recognize.side_effect = [("", 0)] * 3 + [("珠光护手", .97), ("秘术冲拳", .96), ("魔法飞弹", .99)]
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳", "b": "珠光护手", "c": "魔法飞弹"}), ocr=ocr)
    detector.ensure_calibration(2560, 1440)
    window = Rect(0, 0, 2560, 1440)
    region = detector.strip_rect(window)
    frame = np.full((region.height, region.width, 3), 150, np.uint8)
    assert detector.check_strip(frame, window) is None
    now[0] += .2
    assert detector.check_strip(frame, window) is None
    assert ocr.recognize.call_count == 3
    now[0] += .85
    assert detector.check_strip(frame, window).slots == ["a", "b", "c"]


def test_truly_dark_strip_can_still_skip_the_other_columns():
    from unittest.mock import Mock
    ocr = Mock()
    ocr.recognize.return_value = ("", 0)
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳"}), ocr=ocr)
    detector.ensure_calibration(2560, 1440)
    window = Rect(0, 0, 2560, 1440)
    region = detector.strip_rect(window)
    assert detector.check_strip(np.full((region.height, region.width, 3), 20, np.uint8), window) is None
    assert ocr.recognize.call_count == 1


@pytest.mark.parametrize("text,confidence,expected", [
    ("珠光护手", .98, "b"), ("珠光护手", .5, None), ("魔法飞弹", .95, None),
    ("前缀珠光护手", .99, None), ("珠光护手", float("nan"), None)])
def test_tighter_title_must_be_confident_exact_and_distinct(text, confidence, expected):
    from unittest.mock import Mock
    ocr = Mock()
    ocr.recognize.side_effect = [("秘术冲拳", .99), ("", 0), ("魔法飞弹", .99), (text, confidence)]
    detector = AugmentDetector(NameMatcher({"a": "秘术冲拳", "b": "珠光护手", "c": "魔法飞弹"}), ocr=ocr)
    detector.ensure_calibration(2560, 1440)
    window = Rect(0, 0, 2560, 1440)
    region = detector.strip_rect(window)
    strip = np.full((region.height, region.width, 3), 25, np.uint8)
    x0, y0, x1, y1 = detector.calibration.pixel_boxes(2560, 1440)[1]
    center = (x0 + x1) // 2 - region.left
    strip[20:46, center-25:center+25] = 240
    assert detector.check_strip(strip, window).slots == ["a", expected, "c"]
    assert ocr.recognize.call_count == 4


def test_offline_real_ocr_reads_synthetic_chinese(monkeypatch):
    """Real ONNX inference, network blocked. Synthetic typography, NOT gameplay."""
    from PIL import Image, ImageDraw, ImageFont
    model_dir = Path(__file__).resolve().parents[1] / "resources" / "models"
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if not font_path.is_file():
        pytest.skip("Windows Chinese system font required for this synthetic fixture")
    def no_network(*args, **kwargs):
        raise AssertionError("OCR attempted a network connection")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    image = Image.new("RGB", (550, 100), (15, 20, 30))
    ImageDraw.Draw(image).text((20, 12), "秘术冲拳", font=ImageFont.truetype(str(font_path), 55), fill="white")
    ocr = OCR(model_dir)
    text, confidence = ocr.recognize(np.asarray(image)[:, :, ::-1].copy())
    assert text == "秘术冲拳" and confidence >= .9
    from rapidocr.utils.download_file import DownloadFile
    with pytest.raises(RuntimeError, match="禁止联网"):
        DownloadFile.run(None)


def test_still_offer_is_verified_once_before_regular_cache_expiry(monkeypatch):
    from unittest.mock import Mock
    now = [100.]
    monkeypatch.setattr("haikesi.vision.detector.time.monotonic", lambda: now[0])
    ocr = Mock()
    names = {"a": "秘术冲拳", "b": "珠光护手", "c": "魔法飞弹"}
    ocr.recognize.side_effect = [(name, .99) for name in names.values()] * 2
    detector = AugmentDetector(NameMatcher(names), ocr=ocr)
    detector.ensure_calibration(1920, 1080)
    window = Rect(0, 0, 1920, 1080)
    region = detector.strip_rect(window)
    strip = np.full((region.height, region.width, 3), 25, np.uint8)
    first = detector.check_strip(strip, window)
    assert first.slots == list(names) and first.observation == 1
    for offset, reads in ((.1, 3), (.3, 3), (.4, 6), (.8, 6), (1., 6), (3., 6)):
        now[0] = 100 + offset
        seen = detector.check_strip(strip, window)
        assert ocr.recognize.call_count == reads and seen.observation == reads // 3
        assert seen.slots == first.slots and not any(seen.pending_columns)
        assert seen.source == ("strip" if offset == .4 else "cache")
    detector.clear_tracking()
    assert detector._verify_group is detector._verify_at is None


@pytest.mark.parametrize("first,second,accept", [
    (("邦！", .94), None, True), (("邦！", .89), ("邦！", .95), True),
    (("邦！", .89), ("邦！", .88), False), (("邦！", .89), ("回力OK镖", .99), False),
    (("邦！", .79), None, False), (("邦！", float("nan")), None, False),
    (("珠光护手", .99), None, False), (("未知", .99), None, False),
])
def test_layout_recovery_requires_exact_title_and_consistent_anchors(first, second, accept):
    from unittest.mock import Mock
    ocr = Mock()
    ocr.recognize.side_effect = [first, second]
    names = {"a": "回力OK镖", "b": "珠光护手", "c": "邦！"}
    detector = AugmentDetector(NameMatcher(names), ocr=ocr)
    detector.ensure_calibration(1280, 720)
    frame = np.zeros((720, 1280, 3), np.uint8)
    boxes = detector.calibration.pixel_boxes(1280, 720)
    slots = ["a", "b", None]
    texts = [names["a"], names["b"], ""]
    assert detector._recover_column(frame, slots, texts, [boxes[0], boxes[2], None]) is None
    assert detector._recover_column(frame, slots, texts, boxes) is None
    ocr.recognize.assert_not_called()
    result = detector._recover_column(frame, slots, texts, [*boxes[:2], None])
    assert bool(result) is accept
    assert slots[-1] is None and texts[-1] == ""
    if accept:
        assert result == (2, list(names), list(names.values()), boxes)
