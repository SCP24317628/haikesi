"""Offline tests for five-kill band choices, including ambiguous skill names."""
from itertools import permutations
from unittest.mock import Mock

import pytest

from haikesi.app import pick_text
from haikesi.controller import Controller, present_offer
from haikesi.data import DataStore
from haikesi.pentakill import priority_for, spell_names
from haikesi.presentation import hero_html
from haikesi.recognition import RecognitionEngine
from haikesi.runtime import resources
from haikesi.vision.detector import Offer
from haikesi.vision.skill_titles import OfferMatcher
from haikesi.vision.window import Rect


IDS = ["3170", "3171", "3172"]


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("pentakill"))


@pytest.fixture(scope="module")
def names(store):
    return {aid: aug["name"] for aid, aug in store.augments().items()}


def resolve(matcher, texts):
    return matcher.resolve_row([matcher.match(text)[0] for text in texts], texts)


@pytest.mark.parametrize("hero,expected", [("50", "QEW"), ("22", "WQE"), ("99", "EQW")])
def test_order_tracks_hero_not_left_to_right(store, hero, expected):
    order, reason = priority_for(hero)
    page = hero_html(store, hero)
    assert order == expected and reason in page and " ＞ ".join(order) in page
    assert page.index("五杀摇滚") < page.index("助手建议") < page.index("常规技能加点")
    for ids in permutations(IDS):
        rows = store.recommend(hero, list(ids))
        assert [r["skill_key"] for r in rows if r["preferred"]] == [expected[0]]
        for row in rows:
            key = "QWE"[IDS.index(row["id"])]
            badge, title, detail = pick_text(row)
            assert badge == row["skill_key"] == key and title == spell_names(hero)[key]
            assert detail == f"助手建议 · 第 {expected.index(key) + 1} 位"
            assert row["rank"] is row["tier"] is None and row["source"] == "助手建议"
            assert "%" not in detail and "胜率" not in detail


@pytest.mark.parametrize("hero,ids", [
    ("50", ["3170", "3171", None]), ("50", ["3171", "3171", "3170"]),
    ("50", ["3170", "3171", "3176"]), ("50", ["3170", "3171", "3173"]),
    ("50", ["3170", "3171", "1058"]), ("50", [*IDS, None]),
    (None, IDS), ("999999", IDS), ("523", IDS)])
def test_incomplete_mixed_placeholder_or_unsupported_does_not_pick(store, hero, ids):
    rows = store.recommend(hero, ids)
    assert not any(row["preferred"] or row.get("skill_priority") for row in rows)
    assert all("skill_key" not in row for row in rows if row["id"] in ("3176", "1058", None))


def test_all_spell_names_and_formatted_keys_are_hero_scoped(store, names):
    for hid in store.heroes():
        matcher = OfferMatcher(names, hid)
        titles = [spell_names(hid)[key] for key in "QWE"]
        assert resolve(matcher, titles) == IDS, hid
        assert resolve(matcher, [f"{k} - {n}" for k, n in zip("QWE", titles)]) == IDS, hid
        assert resolve(matcher, [f"{n}（{k}）" for k, n in zip("QWE", titles)]) == IDS, hid
        assert resolve(matcher, [*titles, spell_names(hid)["R"]]) == [*IDS, "3173"], hid


def test_skill_matcher_requires_entire_consistent_titles(names):
    matcher = OfferMatcher(names, "99")
    for titles in (["强化Ｑ技能", "W键", "E"], ["重型·Q", "力量(W)", "鞭挞【E】"],
                   ["重型：光之束缚", "W·曲光屏障", "强化透光奇点"],
                   ["重型 Q 光之束缚", "力量 - 强化W", "鞭挞 - 透光奇点（E）"]):
        assert resolve(matcher, titles) == IDS
    for text in ("重型R", "W-光之束缚", "力量E", "Q-W", "厄运小姐", "三相之力",
                 "E技能伤害提升", "你可以按Q技能", "碎裂之火", "Q技能碎片", "Q获得20技能急速"):
        assert matcher.match(text)[0] not in [*IDS, "3173"]
    assert resolve(matcher, ["Q", "W", ""]) == [None] * 3
    assert resolve(matcher, ["E", "E", "Q"]) == [None] * 3
    assert resolve(matcher, ["Q", names["1058"], names["1048"]]) == [None, "1058", "1048"]
    assert matcher.resolve_row(["3170", None, "3172"], ["Q", "W", "E"]) == [None] * 3
    assert resolve(OfferMatcher(names, "76"), ["推倒", "丛林伏击", "挥击"]) == IDS
    assert matcher.exact("鞭答") is matcher.exact("奥义！干鸟") is None
    assert OfferMatcher(names, "28").exact("鞭答") == "3172"
    assert OfferMatcher(names, "85").exact("奥义！干鸟") == "3170"


@pytest.mark.parametrize("hero,collision", [("13", "2123"), ("20", "1329")])
def test_ordinary_namesake_keeps_official_id(names, hero, collision):
    matcher = OfferMatcher(names, hero)
    ordinary = [collision, "1058", "1048"]
    assert resolve(matcher, [names[aid] for aid in ordinary]) == ordinary
    assert resolve(matcher, [spell_names(hero)[k] for k in "QWE"]) == IDS


def test_champion_change_discards_previous_names(tmp_path, store):
    engine = RecognitionEngine(store.augments(), resources() / "models", tmp_path, ocr=Mock())
    for hero, expected in [("117", "3173"), ("143", "3171"), ("99", None), (None, None)]:
        engine.reset(hero_id=hero)
        assert engine.detector.matcher.exact("狂野生长") == expected


def test_visual_revocation_drops_entire_priority(store):
    cards = [Mock(row={}) for i in range(3)]
    boxes = [(400+i*360, 400, 680+i*360, 450) for i in range(3)]
    offer = Offer(IDS, list("QWE"), [100]*3, boxes)
    rect = Rect(0, 0, 1920, 1080)
    present_offer(cards, store, "99", offer, (False,)*3, rect)
    for card in cards:
        card.row = card.present.call_args.args[0]
    assert cards[2].row["preferred"]
    Controller.hide_cards(Mock(cards=cards), (True, False, False))
    assert all(not c.row["preferred"] and not c.row["skill_priority"] for c in cards)
    offer.pending_columns = (False, True, False)
    present_offer(cards, store, "99", offer, (False,)*3, rect)
    assert cards[1].present.call_args.args[0]["pending"]
    assert not cards[2].present.call_args.args[0]["preferred"]


@pytest.mark.parametrize("hero,key,misread", [
    ("77", "W", "坚铁甲胃"), ("84", "R", "我流秘奥义！表里杀缭舌"),
    ("126", "R", "墨丘利之炮/墨丘利之镇"), ("223", "Q", "巨舌鞭答")])
def test_exact_champion_specific_ocr_variants_are_not_general_aliases(names, hero, key, misread):
    matcher = OfferMatcher(names, hero)
    titles = [misread if k == key else spell_names(hero)[k] for k in "QWER"]
    assert resolve(matcher, titles) == IDS + ["3173"]
    assert OfferMatcher(names, "99").exact(misread) is None
    assert resolve(matcher, [misread, names["1048"], names["1058"]]) == [None, "1048", "1058"]
