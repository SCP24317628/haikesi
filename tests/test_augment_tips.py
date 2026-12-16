"""Compare local effect summaries with the full Tencent descriptions, offline."""

import json
import re

import pytest

from haikesi.augment_tips import TIPS
from haikesi.pentakill import SKILL_KEYS
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def descriptions():
    # The shorter tooltip loses SpellName, on-hit tokens and some quest rewards.
    bundle = json.loads((resources() / "tencent/augments.json").read_bytes())
    return {str(row["augmentID"]): re.sub("<[^>]*>", "", row.get("desc") or "")
            for row in bundle["raw"] if "KIWI" in row["mode"]}


def test_only_documented_ordinary_cards_have_short_effects(descriptions):
    assert not TIPS.keys() & SKILL_KEYS.keys()
    for aid, text in TIPS.items():
        assert descriptions.get(aid), aid
        assert re.fullmatch("[一-鿿QWER，、]{8,13}", text), (aid, text)
    # 2087 mixes cost and cooldown. Leave the effect out until it is clear.
    assert "2087" not in TIPS


def test_bound_spells_do_not_read_as_all_spells(descriptions):
    for aid, text in TIPS.items():
        source = descriptions[aid]
        slot = re.search(r"@([QWE])AbilityHaste@", source)
        if slot:
            assert slot[1] + "技能" in text, (aid, text)
        elif "SpellName" in source:
            assert "指定技能" in text, (aid, text)
            assert not re.search("[QWER]", text), (aid, text)


@pytest.mark.parametrize("aid, source_terms, tip_terms", [
    ("1029", ("Item_Keyword_OnHit", "每个目标"), ("攻击特效", "冷却")),
    ("1045", ("灼烧", "基础技能的冷却时间"), ("灼烧", "小技能", "冷却")),
    ("1058", ("Item_Keyword_OnHit", "剩余冷却时间"), ("攻击特效", "剩余冷却")),
    ("1080", ("一定几率",), ("几率", "减伤")),
    ("1156", ("死亡之帽", "中娅沙漏"), ("大帽", "中娅")),
    ("1323", ("定身或缚地", "敌方英雄"), ("定身", "缚地", "英雄")),
    ("1336", ("无尽之刃", "随机"), ("无尽", "随机")),
    ("1392", ("冲刺后", "免疫伤害"), ("雪球", "冲刺后", "免疫")),
    ("2073", ("伤害敌方英雄",), ("英雄", "回血")),
    ("2123", ("另一个技能", "重置"), ("其他技能", "重置")),
    ("3060", ("不再受益于", "技能急速"), ("增伤", "不减冷却")),
    ("3081", ("第一件传说级装备", "无法售出"), ("首件传说", "不能卖")),
    ("3118", ("造成伤害后", "秒内阵亡"), ("伤", "英雄", "很快", "阵亡")),
    ("3150", ("在一个区域内引爆",), ("风暴狂涌", "范围引爆")),
])
def test_trigger_or_limitation_kept_in_short_tip(descriptions, aid, source_terms, tip_terms):
    assert all(term in descriptions[aid] for term in source_terms)
    assert all(term in TIPS[aid] for term in tip_terms)
