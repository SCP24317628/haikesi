"""Synthetic five-kill rows, including cropped titles and a republished 101 list."""
from unittest.mock import Mock

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from haikesi.app import OPTIONS, badge_height, draw_badge, pick_text
from haikesi.controller import present_offer
from haikesi.data import DataStore
from haikesi.pentakill import SKILL_TITLES
from haikesi.recognition import RecognitionEngine
from haikesi.recommendation import recommend
from haikesi.runtime import resources
from haikesi.vision.ocr import OCR
from haikesi.vision.skill_titles import OfferMatcher
from haikesi.vision.window import Rect
from test_release_vision import generated_cards


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("skills"), client=object())


def resolve(matcher, titles):
    return matcher.resolve_row([matcher.match(t)[0] for t in titles], titles)


def test_refresh_without_event_titles_keeps_verified_skill_ids(store, monkeypatch):
    cards = store.augments()
    assert all(cards[aid]["name"] == name for aid, name in SKILL_TITLES.items())
    for aid in SKILL_TITLES:
        del cards[aid]
    monkeypatch.setattr(store, "augments", lambda: cards)
    matcher = OfferMatcher({k: v["name"] for k, v in cards.items()}, "115")
    slots = resolve(matcher, ["五杀摇滚·E键·海克斯爆破雷区", "重型", "五杀乐队 W技能 定点爆破"])
    assert slots == ["3172", "3170", "3171"]
    rows = recommend(store, "115", slots, pure_mode=True)
    assert [pick_text(r)[0] for r in rows] == list("EQW")
    assert [r["skill_rate"] for r in rows] == ["50.17%", "50.64%", "42.93%"]
    assert rows[-1]["skill_sample"] == "小样本 · 834人次"
    assert all(r["known"] and r["source"] == "AramHex" and r["pick_rate"] is None
               and r["tier"] is r["rank"] is r["skill_priority"] is None
               and not r["preferred"] and "持有胜率" in pick_text(r)[2] for r in rows)


def test_partial_requires_distinct_explicit_titles_and_no_mixed_or_ambiguous_cards(store):
    names = {k: v["name"] for k, v in store.augments().items()}
    matcher = OfferMatcher(names, "115")
    assert resolve(matcher, ["强化E技能", "", "弹跳炸弹"]) == ["3172", None, "3170"]
    assert resolve(matcher, ["Q技能", "Q技能", ""]) == [None] * 3
    assert resolve(matcher, ["Q", "W", ""]) == [None] * 3
    assert resolve(matcher, ["Q技能", "W技能", names["1058"]]) == [None, None, "1058"]
    assert resolve(matcher, ["Q技能", "W技能", names["1058"], ""]) == [None, None, "1058", None]
    assert resolve(OfferMatcher(names, "13"), [names["2123"], "W技能", ""]) == ["2123", None, None]
    assert matcher.resolve_row(["3172", None, "3170"], ["E技能", "W技能", "Q技能"]) == [
        "3172", None, "3170"]


def test_real_ocr_partial_then_full_row_has_no_position_based_guess(store, tmp_path):
    from pathlib import Path
    if not Path("C:/Windows/Fonts/msyh.ttc").is_file():
        pytest.skip("Windows Chinese fonts needed for synthetic image")
    models = resources() / "models"
    engine = RecognitionEngine(store.augments(), models, tmp_path, ocr=OCR(models))
    engine.reset(hero_id="115")
    cards = [Mock() for _ in range(3)]
    for center in ("", "五杀摇滚·W技能"):
        titles = ["E技能", center, "Q技能"]
        frame = generated_cards({i: {"name": t} for i, t in enumerate(titles)}, (0, 1, 2), (1920, 1080))
        for _ in range(3):
            offer = engine.scan(frame)
            assert offer
            present_offer(cards, store, "115", offer, (), Rect(0, 0, 1920, 1080), pure_mode=True)
        rows = [card.present.call_args.args[0] for card in cards]
        assert [r.get("skill_key") for r in rows] == ["E", "W" if center else None, "Q"]
        assert [r.get("skill_rate") for r in rows] == ["50.17%", "42.93%" if center else None, "50.64%"]
        if not center:
            assert rows[1]["pending"]


class CaptureText(QPainter):
    def __init__(self, image):
        super().__init__(image)
        self.parts = []

    def drawText(self, *args):
        self.parts.append((args[-1], self.font().pixelSize()))
        return super().drawText(*args)


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("font", [85, 100, 120])
def test_painted_skill_cards_label_full_rate_and_low_sample_or_missing(store, compact, font):
    app = QApplication.instance() or QApplication([])
    assert app
    options = dict(OPTIONS, compact=compact, font=font)
    for hero, aid, rate, small in (("115", "3170", "50.64%", False), ("115", "3171", "42.93%", True),
                                   ("523", "3172", "", False), (None, "3170", "", False)):
        row = recommend(store, hero, [aid], pure_mode=True)[0]
        height = badge_height(row, options)
        assert height == (54 if compact else 82)
        image = QImage(250, height, QImage.Format.Format_ARGB32)
        with CaptureText(image) as painter:
            draw_badge(painter, row, options)
        parts = dict(painter.parts)
        assert row["skill_key"] in parts and "…" not in "".join(parts)
        assert ("小样本" in "".join(parts)) == small
        if rate:
            assert rate in parts and parts[rate] > parts["持有胜率"]
            assert compact or row["skill_sample"] in parts
        else:
            assert "%" not in "".join(parts)
            assert ("暂无持有样本" if hero else "请选择英雄") in parts
