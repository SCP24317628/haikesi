"""Local, explainable play patterns. Official rankings stay unchanged."""
from __future__ import annotations

from dataclasses import dataclass

from .pentakill import SKILL_KEYS


@dataclass(frozen=True)
class Style:
    name: str
    cards: tuple[str, ...]
    items: tuple[str, ...]
    roles: tuple[str, ...]
    tip: str


STYLES = (
    Style("无限技能流", ("1030", "1058", "1388", "2062", "2100", "1068"), ("AbilityHaste",),
          ("mage",), "用急速缩短空窗，留控制打第二轮"),
    Style("心钢成长流", ("1041", "1152", "1181", "1353", "1319", "1361"), ("Health",),
          ("tank", "fighter"), "先站稳前排，有机会再贴身叠层"),
    Style("暴击爆发流", ("1047", "1048", "3123", "1077", "1328", "1336", "1092"),
          ("CriticalStrike",), ("marksman",), "围绕暴击率成型，等控制后集中输出"),
    Style("攻速特效流", ("1079", "1225", "1087", "1022", "1051", "1081"), ("OnHit", "AttackSpeed"),
          ("marksman", "fighter"), "持续普攻触发特效，优先打能安全打到的目标"),
    Style("护盾续航流", ("1037", "1015", "1095", "3149", "1118", "1076"), ("HealShieldPower",),
          ("support",), "把护盾留给爆发时刻，靠治疗打拉扯"),
    Style("反伤前排流", ("2139", "1018", "3265", "3264", "1080", "2138"), ("Armor", "SpellBlock"),
          ("tank",), "顶住第一轮伤害，靠近对手触发反击"),
    Style("法强成长流", ("1204", "1390", "1030", "1097", "2087"), ("SpellDamage",),
          ("mage", "assassin"), "尽早叠法强，围绕第二轮技能打团"),
    Style("灼烧暴击流", ("1045", "1036", "1092", "1319"), ("MagicPenetration",),
          ("mage",), "多次命中维持灼烧，易损能让持续伤害暴击"),
    Style("法力转化流", ("3059", "1311", "1056"), ("Mana",),
          ("mage",), "核对装备的法力收益后再补输出"),
)
# Two-way links with a concrete interaction take priority over broad style hints.
LINKS = (
    ({"1092"}, {"1045", "1036", "1319"}, "灼烧可暴击"),
    ({"1204"}, {"1390", "1353", "1388"}, "加快永久叠层"),
    ({"1041", "1353", "1152"}, {"1181", "1319"}, "生命值转伤害"),
    ({"1047", "1336"}, {"1048", "3123", "1077", "1328", "1092"}, "强化暴击收益"),
    ({"1037"}, {"1015", "1095", "3149", "1118"}, "提高治疗护盾收益"),
    ({"1030"}, {"1390", "1097", "2087"}, "法强转急速"),
)
CONFLICTS = (
    ({"1004"}, {"1088", "1112", "1344", "1349", "3055", "1211"}, "封印大招，收益受限"),
    ({"1205"}, {"1206"}, "物法转化方向相反"),
    ({"2018"}, {"1225", "1079", "1081"}, "攻速会转为急速"),
    ({"1048"}, {"3123"}, "技能暴击效果重叠"),
)
PREFERENCES = {"": "默认", "star": "收藏", "boost": "提高优先", "block": "屏蔽首选"}


def pair_reason(aid, owned, rules):
    return next((reason for a, b, reason in rules
                 if (aid in a and b & owned) or (aid in b and a & owned)), "")


def combos(picks):
    selected = set(picks)
    return [(style, len(selected.intersection(style.cards))) for style in STYLES
            if len(selected.intersection(style.cards)) >= 2]


def review(picks):
    selected = set(picks)
    warnings = {pair_reason(k, selected - {k}, CONFLICTS) for k in selected} - {""}
    return ["注意 · " + msg for msg in sorted(warnings)] + [
        f"{style.name} × {n}　{style.tip}" for style, n in combos(selected)]


def tags(store, key, source, ident, field):
    raw = store._resource(key).get("raw")
    rows = raw.get(source) if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return {}
    return {str(r[ident]): frozenset(v for v in r[field] if isinstance(v, str))
            for r in rows if isinstance(r, dict) and ident in r and isinstance(r.get(field), list)}


class Strategy:
    def __init__(self, store):
        self.roles = tags(store, "heroes", "hero", "heroId", "roles")
        self.equipment = tags(store, "items", "items", "itemId", "types")
        raw = store._resource("items").get("raw")
        if isinstance(raw, dict) and isinstance(raw.get("items"), list):
            for row in raw["items"]:
                if isinstance(row, dict) and "itemId" in row and any(
                        "治疗和护盾强度" in str(row.get(k, "")) for k in ("item_desc", "brawl_mode_desc")):
                    iid = str(row["itemId"])
                    self.equipment[iid] = self.equipment.get(iid, frozenset()) | {"HealShieldPower"}

    def advise(self, rows, hero, selected, items, preferences):
        # Use recommend()'s decision as the gate for complete, comparable groups.
        if any(r.get("id") in SKILL_KEYS for r in rows):
            return rows
        valid = any(r.get("preferred") for r in rows)
        owned = set(selected)
        item_tags = set().union(*(self.equipment.get(i, ()) for i in items))
        roles = self.roles.get(hero, set())
        options = []
        for row in rows:
            aid = row.get("id")
            for field in ("note", "conflict", "reroll"):
                row.pop(field, None)
            row["preferred"] = False
            if not aid or not row.get("tier") or not row.get("rank"):
                continue
            pref = preferences.get(aid)
            conflict = pair_reason(aid, owned, CONFLICTS)
            if aid in owned:
                conflict = "本局已记录"
            if pref == "block" or conflict:
                row.update(note=conflict or "已屏蔽首选", conflict=True, reroll=True)
                continue
            link = pair_reason(aid, owned, LINKS)
            affinity, note = (18, link) if link else (0, "")
            for style in STYLES:
                if aid not in style.cards:
                    continue
                if owned.intersection(style.cards):
                    affinity, note = max((affinity, note), (12, "联动 · " + style.name))
                elif item_tags.intersection(style.items):
                    affinity, note = max((affinity, note), (7, "装备契合 · " + style.name))
                elif roles.intersection(style.roles):
                    affinity, note = max((affinity, note), (2, style.name))
            if pref == "boost":
                affinity, note = affinity + 22, "个人优先"
            elif pref == "star":
                note = "★ " + (note or "个人收藏")
            weak = row["tier"][0] in "CD" and affinity < 7
            row.update(note=note, reroll=weak)
            if valid and not weak:
                options.append((row["rank"] - affinity, row["rank"], row))
        if options:
            options.sort(key=lambda opt: opt[:2])
            if len(options) == 1 or options[0][:2] != options[1][:2]:
                winner = options[0][2]
                winner["preferred"] = True
                if not winner["note"]:
                    winner["note"] = "可选项中排名靠前"
        return rows
