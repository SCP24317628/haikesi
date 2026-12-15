"""Synthetic release checks with the shipped model. No game process or capture."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from haikesi.controller import SHOP_OPEN
from haikesi.data import DataStore
from haikesi.recognition import RecognitionEngine, VisualGuard
from haikesi.vision.detector import Calibration
from haikesi.vision.ocr import OCR
from haikesi.vision.shop import ShopDetector
from test_pick_flicker import replay, scene
from test_shop_detector import panel

RESOURCES = Path(__file__).resolve().parents[1] / "resources"
SIZES = ((1280, 720), (1920, 1080), (2560, 1440), (3440, 1440), (3840, 2160))
IDS = ("1058", "1048", "1077", "1079")


@pytest.fixture(scope="module")
def ocr():
    if not Path("C:/Windows/Fonts/msyh.ttc").is_file():
        pytest.skip("Windows Chinese fonts needed for this synthetic image")
    return OCR(RESOURCES / "models")


def generated_cards(augments, ids, size):
    width, height = size
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", round(30 * height / 1080))
    image = Image.new("RGB", size, (12, 16, 24))
    draw = ImageDraw.Draw(image)
    layout = Calibration.default(*size, count=len(ids))
    for (left, top, right, bottom), aid in zip(layout.pixel_boxes(*size), ids):
        draw.rectangle((left-5, top-100, right+5, bottom+140), fill=(25, 35, 48))
        draw.text(((left+right)//2, (top+bottom)//2), augments[aid]["name"],
                  fill="white", font=font, anchor="mm")
    return np.asarray(image)[:, :, ::-1].copy()


@pytest.mark.parametrize("size", SIZES)
def test_irelia_icathia_quest_real_ocr(size, tmp_path, ocr):
    store = DataStore(RESOURCES / "tencent", tmp_path / "cache")
    engine = RecognitionEngine(store.augments(), RESOURCES / "models", tmp_path, ocr=ocr)
    engine.reset(hero_id="39")
    # Generate the titles independently of the dictionary under test.
    titles = {"1388": "无限循环往复", "1344": "最终形态", "1361": "艾卡西亚的陷落"}
    frame = generated_cards({aid: {"name": name} for aid, name in titles.items()}, list(titles), size)
    for _ in range(3):
        offer = engine.scan(frame)
        assert offer and offer.slots == list(titles)
        assert not any(offer.pending_columns) and not offer.group_changed
        rows = store.recommend("39", offer.slots)
        assert [row["preferred"] for row in rows] == [False, True, False]
        assert (rows[2]["tier"], rows[2]["rank"]) == ("A", 67) and not rows[2]["message"]


@pytest.mark.parametrize("hero_id,titles", [
    ("28", ("憎恨之刺", "引诱", "鞭笞")), ("85", ("奥义！千鸟", "奥义！电刃", "奥义！雷铠"))])
def test_short_spell_ocr_regressions(tmp_path, ocr, hero_id, titles):
    store = DataStore(RESOURCES / "tencent", tmp_path / "cache")
    engine = RecognitionEngine(store.augments(), RESOURCES / "models", tmp_path, ocr=ocr)
    engine.reset(hero_id=hero_id)
    frame = generated_cards({n: {"name": n} for n in titles}, titles, (1920, 1080))
    offer = engine.scan(frame)
    assert offer and offer.slots == ["3170", "3171", "3172"]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("titles", [
    ("Q", "W", "E"), ("Q技能", "W技能", "E技能"), ("光之束缚", "曲光屏障", "透光奇点"),
    ("Q - 光之束缚", "W - 曲光屏障", "E - 透光奇点"), ("重型（Q）", "力量（W）", "鞭挞（E）"),
    ("重型", "力量", "鞭挞"), ("强化 Q 技能", "强化 W 技能", "强化 E 技能")])
def test_pentakill_titles_real_ocr_and_cached_offer(tmp_path, ocr, size, titles):
    store = DataStore(RESOURCES / "tencent", tmp_path / "cache")
    engine = RecognitionEngine(store.augments(), RESOURCES / "models", tmp_path, ocr=ocr)
    engine.reset(hero_id="99")
    cards = {i: {"name": name} for i, name in enumerate(titles)}
    frame = generated_cards(cards, (1, 2, 0), size)
    for _ in range(2):
        offer = engine.scan(frame)
        assert offer and offer.slots == ["3171", "3172", "3170"]
        assert [r["preferred"] for r in store.recommend("99", offer.slots)] == [False, True, False]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("count", [3, 4])
def test_full_dictionary_and_negative_monitor_coordinates(size, count, tmp_path, ocr):
    augments = DataStore(RESOURCES / "tencent", tmp_path / "cache").augments()
    ids = IDS[:count]
    frame = generated_cards(augments, ids, size)
    engine = RecognitionEngine(augments, RESOURCES / "models", tmp_path, ocr=ocr)
    origin = (-size[0], 0)
    assert not ShopDetector().scan(frame, ocr)
    offer = engine.scan(frame, origin)
    assert offer and offer.slots == list(ids)
    assert not any(offer.pending_columns) and not offer.group_changed
    assert all(origin[0] <= x0 < x1 <= 0 and 0 <= y0 < y1 <= size[1]
               for x0, y0, x1, y1 in offer.boxes)
    guard = VisualGuard()
    guard.arm(frame, offer, origin)
    assert guard.unchanged(frame, origin)
    assert all(guard.changed(frame, (0, 0)))


@pytest.mark.parametrize("count", [3, 4])
def test_real_ocr_hides_pending_rerolls_and_recovers(tmp_path, ocr, count):
    augments = DataStore(RESOURCES / "tencent", tmp_path / "cache").augments()
    engine = RecognitionEngine(augments, RESOURCES / "models", tmp_path, ocr=ocr)
    guard = VisualGuard()
    ids = IDS[:count]
    size = (1920, 1080)
    assert engine.scan(generated_cards(augments, ids, size)).slots == list(ids)
    for new, mask in [(("1015", *ids[1:]), (True,) + (False,) * (count-1)),
                      (("1001", "1002", "1004", "1006")[:count], (True,) * count),
                      (ids, (True,) * count)]:
        frame = generated_cards(augments, new, size)
        first = engine.scan(frame)
        assert first is not None
        guard.arm(frame, first)
        assert guard.changed(frame) == mask
        second = engine.scan(frame)
        assert second and second.slots == list(new) and not second.group_changed
        guard.arm(frame, second)
        assert guard.unchanged(frame)


@pytest.mark.parametrize("size", SIZES)
def test_shop_tab_switch_and_dismissal_across_scales(ocr, size):
    detector = ShopDetector()
    background = np.full((size[1], size[0], 3), 26, np.uint8)
    for scale in (.8, .9, 1., 1.1, 1.2):
        for active in range(3):
            image = panel(size, scale=scale, active=active)
            assert detector.scan(image, ocr), (size, scale, active)
            assert detector.scan(image, ocr)
        assert not detector.scan(background, ocr)


@pytest.mark.parametrize("in_shop", (True, False))
def test_interrupted_frame_never_republishes_unfinished_result(in_shop):
    image, offer = scene()
    previous = SHOP_OPEN if in_shop else offer
    frames = [image, np.zeros_like(image), image, image, image, image]
    events = replay([previous, None, None, previous, previous, None], frames=frames)
    published = events.shop_open if in_shop else events.offer
    # Work was submitted on tick zero, then an invalid frame revoked it.
    # Only work requested on tick three or later can contain a valid result.
    assert published.times == [100.4, 100.5]
    assert not (events.offer if in_shop else events.shop_open).times


def test_extended_replay_picks_shop_and_dismissal():
    _, offer = scene()
    cycles = 60
    results = [offer] * 20 + [SHOP_OPEN] * 15 + [None] * 5
    events = replay(results * cycles)
    assert len(events.offer.packets) == cycles * 20
    assert len(events.shop_open.packets) == cycles * 15
    assert len(events.hidden.packets) == 1 + cycles
    for cycle in range(cycles):
        start = 100 + cycle * 4
        assert events.offer.times[cycle * 20] == pytest.approx(start + .1)
        assert events.shop_open.times[cycle * 15] == pytest.approx(start + 2.1)
        assert events.hidden.times[cycle + 1] == pytest.approx(start + 3.6)
