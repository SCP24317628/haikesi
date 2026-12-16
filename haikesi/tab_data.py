"""Offline Tab data. No game state, networking or changes to Tencent rankings.

ARAMKit, patch 16.24, all ranks, updated 2026-12-15:
https://aramkit.cn/zh-CN/augment-rarity (four-stage distribution)
https://aramkit.cn/zh-CN/champions/kaisa (one hero-specific double pick)
22,913,033 matches is the site's overall sample, not a count for any path or pair.
Tencent 101 KIWI effects: https://game.gtimg.cn/images/lol/act/img/js/kiwi/kiwi_augments.json
"""
from __future__ import annotations

from .pentakill import SKILL_KEYS
from .recommendation import top_augments
from .strategy import CONFLICTS, LINKS, TRADEOFFS, pair_match


_QUALITY = {"silver": "S", "gold": "G", "prismatic": "P"}
# Group all 81 sequences by their ordered prefix. For history h and quality q,
# sum weights beginning h+q, divide by the total beginning h, then round to 0.1%.
# Use the proportional bar widths at full precision. The displayed percentages
# round small sequences to zero. Marginal stage transitions use a different pool.
_ODDS = {
    "S": (2.1, 57.2, 40.7),
    "G": (33.3, 40.3, 26.4),
    "P": (32.6, 48.9, 18.5),
    "SS": (40.2, 47.1, 12.7),
    "SG": (24.9, 41.2, 33.9),
    "SP": (35.2, 47.4, 17.4),
    "GS": (22.9, 40.1, 37.0),
    "GG": (26.1, 41.9, 32.0),
    "GP": (34.6, 48.6, 16.8),
    "PS": (35.0, 47.5, 17.5),
    "PG": (33.5, 48.2, 18.3),
    "PP": (36.3, 48.0, 15.7),
    "SSS": (41.1, 45.9, 13.0),
    "SSG": (41.6, 45.6, 12.8),
    "SSP": (40.9, 43.2, 15.9),
    "SGS": (21.5, 34.3, 44.2),
    "SGG": (20.9, 42.8, 36.3),
    "SGP": (34.8, 46.3, 18.9),
    "SPS": (38.6, 44.4, 17.0),
    "SPG": (33.3, 50.4, 16.3),
    "SPP": (36.9, 46.5, 16.6),
    "GSS": (17.1, 31.0, 51.9),
    "GSG": (18.1, 41.3, 40.6),
    "GSP": (34.5, 46.5, 19.1),
    "GGS": (25.5, 36.1, 38.4),
    "GGG": (22.7, 42.3, 35.0),
    "GGP": (33.3, 48.7, 18.0),
    "GPS": (38.8, 44.8, 16.4),
    "GPG": (31.9, 52.5, 15.6),
    "GPP": (35.9, 47.4, 16.7),
    "PSS": (38.5, 44.6, 16.9),
    "PSG": (33.2, 50.5, 16.3),
    "PSP": (36.5, 46.5, 16.9),
    "PGS": (37.7, 44.0, 18.3),
    "PGG": (30.7, 52.2, 17.1),
    "PGP": (35.6, 47.3, 17.2),
    "PPS": (40.1, 45.1, 14.8),
    "PPG": (34.2, 51.0, 14.8),
    "PPP": (36.4, 46.7, 16.9),
}


def next_odds(qualities) -> tuple[float, float, float] | None:
    """Historical silver / gold / prismatic percentages for the next normal offer."""
    if not isinstance(qualities, (tuple, list)) or not 1 <= len(qualities) <= 3:
        return None
    if any(not isinstance(q, str) or q not in _QUALITY for q in qualities):
        return None
    return _ODDS["".join(_QUALITY[q] for q in qualities)]


def _regular(catalog, aid):
    # Pentakill skill upgrades all look gold in the dictionary.
    # Tencent's catalogue and hero rows disagree about 双发快射 (2010).
    if aid in SKILL_KEYS or aid in ("3176", "2010"):
        return None
    row = catalog.get(aid)
    if not isinstance(row, dict) or "KIWI" not in (row.get("modes", ("KIWI",)) or ()):
        return None
    quality = row.get("rarity")
    return quality if isinstance(quality, str) and quality in _QUALITY else None


def quality_of(store, augment_id) -> str | None:
    return _regular(store.augments(), str(augment_id))


def offer_quality(store, ids) -> str | None:
    """Conservative observation only. The round tracker decides when to advance."""
    if not isinstance(ids, (list, tuple)) or len(ids) not in (3, 4):
        return None
    cards = set(map(str, ids))
    if len(cards) != len(ids):
        return None
    catalog = store.augments()
    values = {_regular(catalog, aid) for aid in cards}
    return values.pop() if len(values) == 1 else None


# Curated readings of Tencent's raw on-hit keywords and explicit stat triggers.
# Normalized tooltips sometimes strip {{ Item_Keyword_OnHit }}. Keep the two
# sides separate: two sources of on-hit effects don't necessarily interact.
_EFFECTS = (
    ("1029", "3086", "技能可放出蜂巢，小蜜蜂也带攻击特效。"),
    ("1029", "1058", "技能触发攻击特效，可缩短基础技能冷却。"),
    ("1029", "2016", "技能命中可耗蓝追加魔伤，注意留蓝。"),
    ("3086", "1058", "小蜜蜂附带攻击特效，可缩短基础技能冷却。"),
    ("3086", "2016", "小蜜蜂可触发注魔，留意额外蓝耗。"),
    ("1087 2009 1225 2010", "2016", "额外攻击特效可触发注魔，注意留蓝。"),
    ("1022 1079 1081 3131", "1058", "攻速提高，持续普攻能更快转好小技能。"),
    ("1022 1079 1081 3131", "3016 1051", "更快打出连续普攻，频繁触发额外伤害。"),
    ("1022 1079 1081 3131", "1129 1181 1036", "攻速提高，每次普攻都能追加伤害。"),
    ("1071 1115 1170", "3052", "射程变长，卡在最大射程附近打附伤。"),
    ("1047 1328 1077", "2010", "普攻更容易暴击，触发额外攻击特效。"),
    ("1047 1336", "1118", "暴击率提高，治疗和护盾也更容易暴击。"),
    ("1336", "1048 3123", "装备无尽后，技能暴击也有机会追加暴伤。"),
    ("1030 1388 1373 2100 1004", "3060", "所选技能把急速换成伤害，不再靠急速减冷却。"),
    ("1004 2100", "1098", "获得技能急速的同时提高移速。"),
    ("1030", "1390", "技能命中叠永久法强，技能急速也跟着提高。"),
    ("1030", "1097 3094", "直接提高法强，立刻多一份技能急速。"),
    ("1030", "1205", "额外攻击力转为法强，再提供技能急速。"),
    ("1030", "3059", "装备法力转为法强，再提供技能急速。"),
    ("1030", "1054", "普攻叠法强，进而提高技能急速。"),
    ("1129", "1205 3059 1054", "法强越高，普攻追加的物理伤害越多。"),
    ("1045 1036 2102", "1028", "持续灼烧能反复叠加减甲和减魔抗。"),
    ("1045 1036 2102 3086", "2127", "强化造成的魔法伤害可获得额外增幅。"),
    ("1073 1081 1098 1305 1373 3078", "1026", "拉开移速差，提升对慢速目标的伤害。"),
    ("1019", "1315 1073 1063 1027", "位移技能转好更快，可更频繁触发位移收益。"),
    ("1018 1057 1180 1315 1333 3051 2131", "1314", "获得护盾后可短暂提高适应之力。"),
    ("1018 1315 3051 2131", "1037", "提高护盾强度，触发时能多挡伤害。"),
    ("1067 2073 1060", "1015", "回复生命的同时，对身边敌人造成魔法伤害。"),
    ("3149", "1095 1076 2104 2004 3163", "给更多队友治疗或套盾，带动辅助效果。"),
    ("1141 1005 1324", "1118", "放大治疗和护盾，暴击时收益更高。"),
    ("1141 1005 1324", "1015", "治疗量越高，对最近敌人的伤害越高。"),
    ("3264", "1063 1149 1001 3263", "获得的额外魔抗还能按比例提高。"),
    ("3265", "1063 1149 1001 3263", "获得的额外护甲还能按比例提高。"),
    ("1018", "1149", "定身敌方英雄，同时触发护盾和余震双抗。"),
    ("1018", "1323", "定身敌方英雄时获得护盾，并召唤彗星。"),
    ("1018", "1136", "定身敌方英雄，同时获得护盾和适应之力。"),
    ("1018", "1375", "定身敌方英雄，同时获得护盾和最大生命。"),
    ("1375 1013 3053", "1181", "最大生命值提高，普攻附带更多物理伤害。"),
    ("1041 1353 1056 1375 1013", "1020", "最大生命越高，低血量时能回复得越多。"),
    ("1041 1353 1056 1375 1013", "1344", "最大生命值提高，开大时护盾更厚。"),
    ("1311", "3051", "施法耗蓝翻倍，护盾随实际蓝耗增加。"),
    ("1311 2016", "1060 3121", "补充法力，缓解持续输出的蓝耗。"),
    ("1116 1348", "1187", "多一次闪现，就多一次爆炸减速的机会。"),
    ("1088 3055 3118", "1194 1211 1413 2134", "更常开大，增加触发终极技能效果的机会。"),
    ("1349", "1211", "先交小技能再开大，刷新后补伤害引爆标记。"),
    ("1349", "2134", "开大刷新小技能，在力场里再打一轮。"),
    ("1044", "3086 1076 1416 2139", "减速更强，方便后续技能命中。"),
    ("2088", "1358 1329 1392", "获得雪球，才能使用对应的雪球强化。"),
    ("1007", "2157", "装备死亡之舞后，额外攻击力能提高回血量。"),
    ("1007", "3058", "额外攻击力转为攻速，普攻更频繁。"),
    ("1007", "1205", "额外攻击力转为法强，补强法术输出。"),
    ("3150", "1002", "装备风暴狂涌后，装备急速让风啸更快转好。"),
    ("3150", "2127", "装备风暴狂涌后，提升风啸的范围伤害。"),
    ("3150", "1092", "装备风暴狂涌后，风啸伤害有机会暴击。"),
    ("3078", "1996", "装备咒刃后，施法接普攻同时触发两种效果。"),
    ("3078", "3088", "技能挂标记后，接加速普攻打出标记伤害。"),
    ("2054 2062", "1390", "技能命中更多敌人，有机会多叠永久法强。"),
    ("2054 2062", "1133 1415", "技能覆盖更多敌人，增加触发飞弹的机会。"),
    ("1113", "2103", "用小技能远距离命中，返还冷却并推进任务。"),
)


def _build_links():
    links = {}
    for left, right, reason in _EFFECTS:
        for a in left.split():
            for b in right.split():
                links.setdefault(a, {})[b] = reason
                links.setdefault(b, {})[a] = reason
    # Reuse the existing mechanics only. No matchup, gear score or reranking.
    for left, right, reason in LINKS:
        for a in sorted(left):
            for b in sorted(right):
                links.setdefault(a, {}).setdefault(b, reason)
                links.setdefault(b, {}).setdefault(a, reason)
    return links


_LINKS = _build_links()


def synergies(store, hero_id, picks) -> list[tuple[str, str, str, str]]:
    """Explain one held card, falling back only to a verified hero top-three card."""
    hid = str(hero_id)
    if not hid.isascii() or not hid.isdigit() or hid.startswith("0") or len(hid) > 10:
        return []
    detail = store.hero_detail(hid)
    available = {str(row["id"]) for row in detail.get("augments", ())}
    if not available:
        return []
    catalog = store.augments()
    held = list(dict.fromkeys(str(a) for a in picks or () if _regular(catalog, str(a))))
    known = set(held)

    # Later selections can make an otherwise useful interaction irrelevant.
    def blocked(aid):
        return bool(pair_match(aid, known, CONFLICTS)[0] or pair_match(aid, known, TRADEOFFS)[0])

    def partners(anchors):
        for a in sorted(anchors, key=lambda key: key != "1029"):
            if a not in _LINKS or not _regular(catalog, a) or blocked(a):
                continue
            rows = []
            for b in sorted(_LINKS[a], key=lambda key: key not in known):
                if (b not in known and b not in available) or not _regular(catalog, b) or blocked(b):
                    continue
                label = ("卡莎双选胜率 61.9%" if hid == "145" and {a, b} == {"1029", "3086"}
                         else "效果推断")
                rows.append((a, b, _LINKS[a][b], label))
                if len(rows) == 3:
                    break
            if rows:
                return rows
        return []

    return partners(held) or partners(top_augments(store, hid, detail))
