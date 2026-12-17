"""Off-screen, synthetic shop detection only. No game, window, or desktop capture."""
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from haikesi.vision.ocr import OCR
from haikesi.vision.shop import ShopDetector


@pytest.fixture(scope="module")
def local_ocr():
    return OCR(Path(__file__).resolve().parents[1] / "resources" / "models")


def panel(size=(1920, 1080), labels=("推荐", "全部装备", "配装方案"),
          scale=1., active=0, offset=(0., 0.), bold=True, background=(5, 20, 32)):
    w, h = size
    image = Image.new("RGB", size, (65, 111, 77))
    draw = ImageDraw.Draw(image)
    font_path = Path("C:/Windows/Fonts") / ("msyhbd.ttc" if bold else "msyh.ttc")
    if not font_path.is_file():
        pytest.skip("Generated Chinese tab labels require a Chinese font")
    unit = h * scale
    font = ImageFont.truetype(str(font_path), round(.017 * unit))
    x = round(w/2 - .51*unit + offset[0]*w)
    y = round(h/2 - .36*unit + offset[1]*h)
    draw.rectangle((x, y, x+1.02*unit, y+.72*unit), fill=background, outline=(177, 144, 81), width=2)
    draw.rectangle((x+.055*unit, y+.008*unit, x+.58*unit, y+.054*unit), outline=(155, 120, 69))
    for i, word in enumerate(labels):
        center = (x + (.14 + .165*i)*unit, y+.03*unit)
        draw.text(center, word, font=font, anchor="mm",
                  fill=(248, 233, 193) if active == i else (163, 155, 133))
        if active == i:
            draw.line((center[0]-.06*unit, y+.052*unit, center[0]+.06*unit, y+.052*unit),
                      fill=(240, 190, 100), width=2)
    for i in range(3):
        for j in range(5):
            left = x + (.1 + .087*j)*unit
            top = y + (.22 + .091*i)*unit
            draw.rectangle((left, top, left+.064*unit, top+.064*unit),
                           fill=(105, 60 + 9*i, 127 + 8*j), outline=(191, 159, 88))
    return np.asarray(image)[:, :, ::-1].copy()


@pytest.mark.parametrize("size,labels,scale,active,offset,bold", [
    ((1280, 720), ("推荐", "全部装备", "配装方案"), 1., 0, (0., 0.), True),
    ((1920, 1080), ("推荐", "所有物品", "装备方案"), .8, 1, (-.065, .04), False),
    ((2560, 1440), ("推荐装备", "所有装备", "装备套装"), 1.2, 2, (.05, -.02), True),
    ((3440, 1440), ("推荐", "全部物品", "配装方案"), 1., 0, (-.1, .1), False),
    ((3840, 2160), ("推荐", "全部装备", "配装方案"), 1., 2, (0., 0.), True),
    ((1440, 1080), ("所有物品", "配装方案"), 1., 0, (0., 0.), False),
    ((1920, 1080), ("推荐", "配装方案"), .9, 1, (0., 0.), True),
])
def test_offline_ocr_shop_open_repeat_and_close(local_ocr, size, labels, scale, active, offset, bold):
    frame = panel(size, labels, scale, active, offset, bold)
    detector = ShopDetector()
    spy = Mock(wraps=local_ocr)
    assert detector.scan(frame, spy)
    from haikesi.shop_overlay import shop_rect
    from haikesi.vision.window import Rect
    w, h = size
    game = Rect(-w-50, -60, w, h)
    bounds = detector.bounds(game)
    x = game.left + round(w/2-.51*h*scale+offset[0]*w)
    y = game.top + round(h/2-.36*h*scale+offset[1]*h)
    assert bounds.top <= y and bounds.left <= x and bounds.right >= x + int(1.02*h*scale)
    for align in ("left", "center", "right"):
        for preset in ("small", "medium", "large"):
            target = shop_rect(game, options={"shop_size": preset, "shop_align": align}, bounds=bounds)
            assert target and target.bottom <= bounds.top
            assert game.left <= target.left < target.right <= game.right
    assert detector.scan(frame, spy)
    assert bounds == detector.bounds(game)
    assert not detector.scan(np.full_like(frame, 32), spy)
    assert detector.scan(frame, spy)
    spy.recognize.assert_called_once()
    assert spy.recognize.call_args.args[0].shape[0] == 36
    spy.detect.assert_not_called()


@pytest.mark.parametrize("labels", [
    ("推荐", "天赋符文", "技能加点"),
    ("秘术冲拳", "珠光护手", "魔法飞弹"),
    ("所有物品", "胜率排行", "使用次数"),
    ("配装方案", "所有物品", "推荐"),
    ("对局统计", "装备记录", "退出游戏"),
])
def test_other_panels_rejected_even_in_shop_colors(local_ocr, labels):
    frame = panel(labels=labels)
    detector = ShopDetector()
    spy = Mock(wraps=local_ocr)
    assert not detector.scan(frame, spy)
    assert spy.recognize.call_count <= 1


def test_blank_map_one_label_or_wrong_panel_color_cannot_trigger_recognition():
    ocr = Mock()
    detector = ShopDetector()
    for frame in (None, np.zeros((4, 4), np.uint8), np.zeros((1080, 1920, 3), np.uint8),
                  panel(labels=("推荐",)), panel(background=(102, 130, 75))):
        assert not detector.scan(frame, ocr)
    ocr.recognize.assert_not_called()
    ocr.detect.assert_not_called()


def test_low_confidence_and_missing_tabs_close_immediately():
    ocr = Mock()
    detector = ShopDetector()
    frame = panel()
    ocr.recognize.return_value = ("推荐 全部装备 配装方案", .96)
    assert detector.scan(frame, ocr)
    assert not detector.scan(panel(labels=()), ocr)
    ocr.recognize.return_value = ("推荐 所有物品 配装方案", .4)
    assert not detector.scan(panel(labels=("推荐", "所有物品", "配装方案")), ocr)
    assert ocr.recognize.call_count == 2


def test_animated_surroundings_do_not_trigger_repeat_ocr_or_keep_shop_open(local_ocr):
    frame = panel()
    outside = (frame == (77, 111, 65)).all(axis=2)
    rng = np.random.default_rng(7)
    backdrop = rng.integers(0, 256, size=frame.shape, dtype=np.uint8)
    frame[outside] = backdrop[outside]
    detector = ShopDetector()
    spy = Mock(wraps=local_ocr)
    assert detector.scan(frame, spy)
    frame[outside] = 255 - backdrop[outside]
    assert detector.scan(frame, spy)
    assert not detector.scan(backdrop, spy)
    spy.recognize.assert_called_once()
