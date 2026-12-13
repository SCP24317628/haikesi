"""Generated-title layout replay. Not a substitute for annotated game frames."""
from pathlib import Path
import socket
import time

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from haikesi.recognition import RecognitionEngine
from haikesi.vision.detector import Calibration
from haikesi.vision.ocr import OCR


@pytest.fixture(scope="module")
def local_ocr():
    models = Path(__file__).resolve().parents[1] / "resources" / "models"
    return OCR(models)


@pytest.mark.parametrize("count", [3, 4])
def test_real_ocr_generated_card_layout(count, tmp_path, monkeypatch, local_ocr):
    def no_network(*args, **kwargs):
        raise AssertionError("Unexpected network request during replay")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    names = ["秘术冲拳", "珠光护手", "魔法飞弹", "战争交响乐"][:count]
    augments = {str(i): {"name": name} for i, name in enumerate(names)}
    frame = Image.new("RGB", (1920, 1080), (12, 16, 24))
    draw = ImageDraw.Draw(frame)
    font_path = Path("C:/Windows/Fonts/msyh.ttc")
    if not font_path.is_file():
        pytest.skip("Windows Chinese font required for generated typography")
    font = ImageFont.truetype(str(font_path), 30)
    calibration = Calibration.default(1920, 1080, count=count)
    for box, name in zip(calibration.pixel_boxes(1920, 1080), names):
        x0, y0, x1, y1 = box
        draw.rectangle((x0-5, y0-150, x1+5, y1+240), fill=(25, 35, 48))
        draw.text(((x0+x1)//2, (y0+y1)//2), name, fill="white", font=font, anchor="mm")
    image = np.asarray(frame)[:, :, ::-1].copy()
    engine = RecognitionEngine(augments, Path(), tmp_path, ocr=local_ocr)
    offer = None
    for _ in range(4):
        offer = engine.scan(image)
        if offer and all(offer.slots):
            break
    assert offer is not None and offer.slots == [str(i) for i in range(count)]
    assert len(offer.boxes) == count
    engine.reset()
    assert engine.detector._stable is None


@pytest.mark.parametrize("count", [3, 4])
def test_blank_first_probe_does_not_cache_empty_row_or_delay_dismissal(
        count, tmp_path, monkeypatch, local_ocr):
    """Exercise the real title model with the first probed column empty."""
    font_file = Path("C:/Windows/Fonts/msyhbd.ttc")
    if not font_file.is_file():
        pytest.skip("Windows Chinese font required for generated typography")
    font = ImageFont.truetype(str(font_file), 39)
    width, height = 2560, 1440
    names = ["坦克引擎", "珠光护手", "死亡之环", "歌利亚巨人"][:count]
    engine = RecognitionEngine({str(i): name for i, name in enumerate(names)},
                               Path(), tmp_path, ocr=local_ocr)
    detector = engine.detector
    detector.calibration = Calibration.default(width, height, count=count)
    detector.calibration.guess = False
    boxes = detector.calibration.pixel_boxes(width, height)
    frame = Image.new("RGB", (width, height), (25, 39, 47))
    draw = ImageDraw.Draw(frame)
    def draw_title(i):
        x0, y0, x1, y1 = boxes[i]
        draw.text(((x0+x1)//2, (y0+y1)//2), names[i], fill=(247, 236, 212), font=font, anchor="mm")
    for i in range(1, count):
        draw_title(i)
    def no_full_scan(*args):
        raise AssertionError("A slow full-image search blocked the strip result")
    monkeypatch.setattr(detector, "scan_full", no_full_scan)
    partial = engine.scan(np.asarray(frame)[:, :, ::-1].copy())
    assert partial and partial.slots == [None] + [str(i) for i in range(1, count)]
    draw_title(0)
    complete_frame = np.asarray(frame)[:, :, ::-1].copy()
    assert engine.scan(complete_frame).pending_columns[0]
    assert engine.scan(complete_frame).slots == [str(i) for i in range(count)]
    assert engine.scan(np.full_like(complete_frame, 23)) is None
    assert detector.confirming_disappearance
