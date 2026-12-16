"""Local, explainable play patterns. Official rankings stay unchanged."""
from __future__ import annotations

from dataclasses import dataclass

from .augment_tips import TIPS
from .match_plan import MatchPlanner, canonical
from .pentakill import SKILL_KEYS, spell_names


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
    Style("心钢成长流", ("1041", "1152", "1181", "1353"), ("Health",),
          ("tank", "fighter"), "先站稳前排，有机会再贴身叠层"),
    Style("暴击爆发流", ("1047", "1048", "3123", "1077", "1328", "1336", "1092"),
          ("CriticalStrike",), ("marksman",), "围绕暴击率成型，等控制后集中输出"),
    Style("攻速特效流", ("1079", "1225", "1087", "1022", "1051", "1081"), ("OnHit", "AttackSpeed"),
          ("marksman", "fighter"), "持续普攻触发特效，优先打能安全打到的目标"),
    Style("护盾续航流", ("1037", "1015", "1095", "3149", "1118", "1076"), ("HealShieldPower",),
          ("support",), "把护盾留给爆发时刻，靠治疗打拉扯"),
    Style("反伤前排流", ("2139", "1018", "3265", "3264", "1080", "2138"), ("Armor", "SpellBlock"),
          ("tank",), "双抗按对手伤害类型选，别只堆一种"),
    Style("法强成长流", ("1204", "1390", "1030", "1097"), ("SpellDamage",),
          ("mage", "assassin"), "尽早叠法强，围绕第二轮技能打团"),
    Style("灼烧暴击流", ("1045", "1036", "2102", "1092"), (),
          ("mage",), "先叠灼烧，有易损时持续伤害也能暴击"),
    Style("法力转化流", ("3059", "1311", "1056"), ("Mana",),
          ("mage",), "核对装备的法力收益后再补输出"),
)

# Only interactions with an identifiable source and beneficiary affect rank.
# Groups in STYLES are for browsing and explanatory context only.
LINKS = (
    ({"1092"}, {"1045", "1036", "2102"}, "灼烧可暴击"),
    ({"1045"}, {"1036", "2102"}, "灼烧缩短小技能冷却"),
    ({"1204"}, {"1390"}, "加快永久叠层"),
    ({"1041", "1353", "1056"}, {"1181"}, "血量提高普攻伤害"),
    ({"1047"}, {"1048", "3123"}, "提高技能暴击率"),
    ({"1047"}, {"1077", "1328"}, "普攻更易触发暴击收益"),
    ({"1047"}, {"1092"}, "提高持续伤害暴击率"),
    ({"1047", "1048", "3123", "1092", "1077", "1328"}, {"1080"}, "暴击率也能减伤"),
    ({"1037"}, {"1015"}, "治疗提高可增加伤害"),
    ({"1037"}, {"3149", "1118"}, "强化治疗和护盾"),
    ({"1030"}, {"1390", "1097", "3094"}, "法强转急速"),
    ({"1129"}, {"1390", "1097", "3094"}, "法强增加普攻伤害"),
    ({"1098"}, {"1388", "1030", "1373"}, "技能急速提高移速"),
    ({"1324"}, {"3264", "3265", "3263"}, "双抗强化治疗和护盾"),
    ({"3036"}, {"1311"}, "叠蓝提高技能收益"),
    ({"3036"}, {"1056"}, "蓝量提高生命值"),
    ({"1058"}, {"1029", "1087", "2009", "1225", "2010"}, "攻击特效缩短小技能冷却"),
)
CONFLICTS = (
    ({"1004"}, {"1088", "1112", "1344", "1349", "3055", "1211", "3118", "1194", "1011", "1413", "2134"},
     "封印大招，收益受限"),
    ({"1205"}, {"1206"}, "物法转化方向相反"),
)
# Trade-offs are not symmetric lockouts. The original stats or a subset of
# effects can still be valuable, and we cannot assume an order of conversion.
HASTE_KEYS = {"1103": "Q", "1150": "W", "1151": "E"}
SPEED = {"1022", "1079", "1081", "1225", "1322", "1328", "1379", "2096", "3085", "3131", "3134"}
TRADEOFFS = (
    ({"1048"}, {"3123"}, "技能暴击效果重叠"),
    ({"3060"}, {*HASTE_KEYS, "1068", "2100"}, "若为同一技能，急速改为增伤，不再减冷却"),
    ({"3058"}, {"2018", "3018"}, "攻击力转攻速后还有转化，别把两份收益相加"),
    ({"2018"}, {"3018"}, "两张都会转化攻速，别重复计算收益"),
    ({"2018"}, SPEED, "攻速转为技能急速，不会直接加快普攻"),
    ({"3018"}, SPEED, "攻速可转为暴击伤害，实际攻速收益会变化"),
    ({"3059"}, {"1056", "1311"}, "装备法力转法强，其他来源的法力仍有收益"),
    ({"3063"}, {"1041", "1181", "1353", "1056"}, "额外生命转穿甲，别按原血量估算"),
    ({"1206"}, {"1030", "1129"}, "法强转攻击力，法强加成受限"),
)
PREFERENCES = {"": "默认", "star": "收藏", "boost": "提高优先", "block": "屏蔽首选"}


@dataclass(frozen=True)
class Requirement:
    names: tuple[str, ...]
    active: str
    short: str
    condition: str


# Some upgrades grant a reward immediately but the named effect still
# requires a specific item. Missing inventory is not proof it is absent.
REQUIRES = {
    "1152": Requirement(("心之钢",), "还需叠层达标", "需心之钢叠够层数", "持有心之钢并叠够层数才能完成任务"),
    "1319": Requirement(("日炎圣盾", "璀璨回响"), "献祭可赚金币", "靠日炎或璀璨回响赚金币", "先拿金币，持续收益需要日炎圣盾或璀璨回响"),
    "1336": Requirement(("无尽之刃",), "暴击可额外增伤", "出无尽后暴击可额外增伤", "先拿金币和暴击率，额外暴伤需装备无尽之刃"),
    "1320": Requirement(("收集者",), "提高处决血线", "需收集者提高处决血线", "先拿金币，处决强化需要收集者"),
    "3150": Requirement(("风暴狂涌",), "风啸范围引爆", "需风暴狂涌触发范围引爆", "先拿金币，风啸范围引爆需要风暴狂涌"),
    "1318": Requirement(("中娅沙漏", "探索者的护臂", "沃格勒特的巫师帽"), "金身时可移动", "需中娅等金身装备", "使用中娅、护臂或巫师帽的金身时可以移动"),
    "1379": Requirement(("花晓之剑",), "提高攻击治疗", "花晓之剑治疗增强", "普攻伤害降低，治疗加成需要花晓之剑"),
    "2157": Requirement(("死亡之舞",), "击杀参与可回血", "需死亡之舞延迟伤害", "需装备死亡之舞，才能获得强化的延迟伤害和回复效果"),
    "2140": Requirement(("贪欲九头蛇",), "装备效果升级", "需贪欲九头蛇", "装备贪欲九头蛇后才能使用强化效果"),
    "2143": Requirement(("焚天",), "装备效果升级", "需焚天", "装备焚天后才能使用强化效果"),
    "1996": Requirement(("耀光", "三相之力", "巫妖之祸", "冰脉护手", "黄昏与黎明", "夺萃之镰"), "咒刃增伤回血", "需咒刃装备触发增伤回血", "先拿金币，用耀光等装备触发咒刃才能增伤回血"),
}
ITEM_LINKS = {
    "1092": (("兰德里的折磨", "黯炎火炬", "日炎圣盾", "璀璨回响"), "持续伤害可暴击"),
    "1045": (("兰德里的折磨",), "灼烧缩短小技能冷却"),
    "1041": (("心之钢",), "提高心钢伤害"),
    "1037": (("救赎", "炽热香炉"), "提升治疗护盾强度"),
}
# A completed item's stat only matters if the candidate explicitly scales on it.
SCALING = {
    "1181": ("Health", "血量提高普攻伤害"),
    "1030": ("SpellDamage", "法强转急速"),
    "1129": ("SpellDamage", "法强提高普攻伤害"),
    "1098": ("AbilityHaste", "急速提高移速"),
    "1080": ("CriticalStrike", "暴击率也能减伤"),
    "1056": ("Mana", "蓝量提高生命值"),
    "1311": ("Mana", "蓝量提高技能收益"),
    "3059": ("Mana", "装备法力转法强"),
    "3265": ("Armor", "放大额外护甲收益"),
    "3264": ("SpellBlock", "放大额外魔抗收益"),
}


# Champion-specific examples only explain play patterns. Their value is
# already represented in the champion leaderboard and is not counted twice.
HERO_TIPS = {
    ("45", "1030"): "被动叠法强，额外加急速",
    ("45", "1204"): "配合被动叠永久法强",
    ("75", "1204"): "用Q补刀叠永久层数",
    ("14", "1181"): "W叠血量，普攻更痛",
    ("31", "1181"): "盛宴叠血量，普攻更痛",
    ("50", "1181"): "收集魂屑叠血强化普攻",
    ("50", "1015"): "大招回血也能造成伤害",
    ("223", "1181"): "堆血量也能强化普攻",
    ("99", "1149"): "Q禁锢后加双抗并减速",
    ("40", "1037"): "强化E护盾和R治疗",
    ("22", "1044"): "普攻和W减速更强",
    ("164", "1058"): "穿插普攻缩短小技能冷却",
}


# A normal badge leaves 157 px at 11–12 px per Chinese character.
# Preserve the complete wording in the expanded view.
COMPACT = {
    "灼烧缩短小技能冷却": "灼烧减冷却",
    "攻击特效缩短小技能冷却": "特效减冷却",
    "持续伤害可暴击": "持续伤可暴击",
    "血量提高普攻伤害": "堆血加普攻伤害",
    "普攻更易触发暴击收益": "提高暴击收益",
    "暴击率也能减伤": "暴击率可减伤",
    "双抗强化治疗和护盾": "双抗增强奶盾",
    "治疗提高可增加伤害": "治疗转伤害",
    "法强提高普攻伤害": "法强强化普攻",
    "法强增加普攻伤害": "法强强化普攻",
    "放大额外护甲收益": "增幅护甲",
    "放大额外魔抗收益": "增幅魔抗",
    "提高技能暴击率": "技能更易暴击",
    "提高持续伤害暴击率": "持续伤害易暴击",
    "技能急速提高移速": "急速加移速",
}


def with_partner(name, effect):
    text = f"配{name}，{effect}"
    if len(text) <= 14:
        return text
    shorter = f"配{name}，{COMPACT.get(effect, effect)}"
    return shorter if len(shorter) <= 14 else effect


def matches(aid, owned, rules):
    for left, right, reason in rules:
        targets = right if aid in left else left if aid in right else None
        if not targets:
            continue
        for key in sorted(targets.intersection(owned)):
            yield key, reason


def pair_match(aid, owned, rules):
    return next(matches(aid, owned, rules), ("", ""))


def pair_reason(aid, owned, rules):
    return pair_match(aid, owned, rules)[1]


def combos(picks):
    selected = set(picks)
    return [(style, len(selected.intersection(style.cards))) for style in STYLES
            if len(selected.intersection(style.cards)) >= 2]


def review(picks):
    selected = set(picks)
    warnings = {reason for k in selected for _, reason in matches(k, selected, CONFLICTS + TRADEOFFS)}
    return ["注意 · " + msg for msg in sorted(warnings)] + [
        f"{style.name} × {n}　{style.tip}" for style, n in combos(selected)]


def tags(store, key, source, ident, field):
    raw = store._resource(key).get("raw")
    rows = raw.get(source) if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return {}
    return {str(r[ident]): frozenset(v for v in r[field] if isinstance(v, str))
            for r in rows if isinstance(r, dict) and ident in r and isinstance(r.get(field), list)}


@dataclass(frozen=True)
class Evidence:
    brief: str
    detail: str
    bonus: int = 0
    note: str = ""
    caution: bool = False
    avoid: bool = False


class Strategy:
    def __init__(self, store):
        self.cards = store.augments()
        self.items = store.items()
        self.planner = MatchPlanner(store, self.items)
        self.roles = tags(store, "heroes", "hero", "heroId", "roles")
        self.equipment = tags(store, "items", "items", "itemId", "types")

    def _name(self, aid):
        return self.cards.get(aid, {}).get("name") or "已选强化"

    def _inventory(self, items):
        # Stable order for equivalent inventories, even when slots move.
        keys = sorted({canonical(i) for i in items if self.items.get(canonical(i), {}).get("name")},
                      key=lambda i: (-(self.items[i].get("price") or 0), i))
        return {self.items[i]["name"]: i for i in keys}

    def _required(self, aid, gear):
        if aid == "2141":
            missing = [n for n in ("贪欲九头蛇", "巨型九头蛇", "亵渎九头蛇") if n not in gear]
            if missing and "终极九头蛇" not in gear:
                return Evidence(f"还需{len(missing)}件九头蛇", "任务还需" + "、".join(missing), caution=True)
            return Evidence("三件九头蛇已齐", "终极九头蛇的装备条件已满足", 18, "装备契合")
        if aid == "1156":
            if "沃格勒特的巫师帽" in gear:
                return Evidence("已持有巫师帽", "巫师帽已合成，无需再买大帽和中娅", 18, "装备契合")
            missing = [n for n in ("灭世者的死亡之帽", "中娅沙漏") if n not in gear]
            if not missing:
                return Evidence("大帽和中娅已齐", "大帽和中娅都已买，巫师帽任务的装备条件已满足", 18, "装备契合")
            if len(missing) == 1:
                other = "中娅沙漏" if missing[0] != "中娅沙漏" else "灭世者的死亡之帽"
                return Evidence("还需" + missing[0], f"已买「{other}」，任务还需「{missing[0]}」", caution=True)
            return Evidence("需集齐大帽和中娅", "先拿无用大棒，需同时持有大帽和中娅才能完成任务", caution=True)
        req = REQUIRES.get(aid)
        if not req:
            return None
        name = next((n for n in req.names if n in gear), None)
        if not name:
            return Evidence(req.short, req.condition, caution=True)
        return Evidence(with_partner(name, req.active), f"已买「{name}」，{req.active}", 12, "装备契合 · " + name)

    def _warning(self, aid, selected):
        if aid in selected:
            return Evidence("本局已记录", "本局已经记录过这张强化", avoid=True)
        key, conflict = pair_match(aid, selected, CONFLICTS)
        if key:
            name = self._name(key)
            if "1004" in (key, aid):
                if key == "1004":
                    return Evidence("回归基本功已封大招", f"「{name}」封印大招，这张卡难以生效",
                                    note=conflict, avoid=True)
                return Evidence(f"封大招，影响{name}", f"选它会封印大招，已选的「{name}」难以生效",
                                note=conflict, avoid=True)
            return Evidence(f"与{name}冲突", f"已选「{name}」，{conflict}", note=conflict, avoid=True)
        key, trade = pair_match(aid, selected, TRADEOFFS)
        if not key:
            # A third card can change the stat supplied by a pair, even when
            # the new card is not itself one of the converters.
            if "1206" in selected and selected & {"1030", "1129"} and aid in {"1097", "1390", "3094"}:
                return Evidence("法强会转为攻击力", "已有魔法转物理，别把这份法强再算作技能急速或普攻附伤", caution=True)
            if {"3063", "1056"} <= selected and aid == "3036":
                return Evidence("叠蓝后额外生命转穿甲", "由心及物提供的额外生命会受溺水之赠礼影响，别按原血量估算", caution=True)
            return None
        name = self._name(key)
        if aid == "3123":
            return Evidence("与珠光护手效果重叠", "珠光护手已覆盖全部技能，指定技能的暴击效果重叠，仍有暴击率",
                            note=trade, avoid=True)
        if aid == "1048":
            return Evidence("可扩展至其他技能", "珠光手镯只覆盖指定技能，珠光护手仍能让其他技能暴击",
                            note=trade, caution=True)
        if "3060" in (key, aid):
            brief = "同技能则急速增伤不减冷却"
        elif "3058" in (key, aid):
            brief = "攻速可能再次转化"
        elif "2018" in (key, aid) and "3018" in (key, aid):
            brief = "两张都要转化攻速"
        elif "2018" in (key, aid):
            brief = "攻速转急速，不加快普攻"
        elif "3018" in (key, aid):
            brief = "攻速可转暴伤，留意攻速"
        elif "3059" in (key, aid):
            brief = "装备法力会转法强"
        elif "3063" in (key, aid):
            brief = "额外生命会转穿甲"
        else:
            brief = "法强转攻击力，收益受限"
        return Evidence(brief, f"搭配「{name}」时，{trade}", note=trade, caution=True)

    def _gear_link(self, aid, gear):
        names, benefit = ITEM_LINKS.get(aid, ((), ""))
        name = next((n for n in names if n in gear), None)
        if name:
            return Evidence(with_partner(name, benefit), f"已买「{name}」，{benefit}", 10, "装备契合 · " + name)
        if aid in SCALING:
            tag, benefit = SCALING[aid]
            for name, iid in gear.items():
                if (self.items[iid].get("price") or 0) >= 2000 and tag in self.equipment.get(iid, ()):
                    return Evidence(with_partner(name, benefit), f"已买「{name}」，{benefit}", 5, "装备契合 · " + name)
        return None

    @staticmethod
    def _links(aid, selected):
        return [(key, effect) for key, effect in matches(aid, selected, LINKS)
                if not ("1206" in selected and key == "1030" and aid == "1098")]

    def _explain(self, aid, selected, gear, hero=None):
        warning = self._warning(aid, selected)
        if warning:
            return warning
        condition = self._required(aid, gear)
        if condition:
            return condition
        equipment = self._gear_link(aid, gear)
        links = self._links(aid, selected)
        if links:
            key, reason = links[0]
            name = self._name(key)
            partners = "、".join(f"「{self._name(k)}」" for k, r in links if r == reason)
            why = f"已选{partners}，{reason}"
            # Mention an independent interaction, without multiplying the
            # bonus for every item or every copy of the same stat.
            other = next(((k, r) for k, r in links if r != reason), None)
            if other:
                why += f"。配「{self._name(other[0])}」，{other[1]}"
            elif equipment:
                why += "。" + equipment.detail
            return Evidence(with_partner(name, reason), why, 14, reason)
        if equipment:
            return equipment
        effect = TIPS.get(aid, "")
        if aid in HASTE_KEYS:
            key = HASTE_KEYS[aid]
            skill = spell_names(hero).get(key)
            if skill:
                return Evidence(f"{key}「{skill}」冷却更短", f"{key}「{skill}」获得技能急速")
        if aid == "1004" and (ult := spell_names(hero).get("R")):
            return Evidence(f"封印R「{ult}」", f"封印大招「{ult}」，换取小技能伤害、治疗、护盾和急速")
        if hero and (tip := HERO_TIPS.get((str(hero), aid))):
            return Evidence(tip, tip)
        for style in STYLES:
            if aid in style.cards:
                key = next((k for k in style.cards if k in selected and k not in REQUIRES), None)
                if key:
                    return Evidence(effect, f"和「{self._name(key)}」同属{style.name}，{effect}", note=style.name)
        return Evidence(effect, effect)

    def followups(self, selected, items, preferences, ranks):
        """Suggest actual pairings, using the same conflicts and conditions as the offer."""
        owned = set(selected)
        gear = self._inventory(items)
        candidates = set()
        for left, right, _ in LINKS:
            if left & owned:
                candidates.update(right)
            if right & owned:
                candidates.update(left)
        result = []
        for aid in candidates - owned:
            if aid not in self.cards or not ranks.get(aid) or preferences.get(aid) == "block":
                continue
            why = self._explain(aid, owned, gear)
            if why.bonus and not why.caution and not why.avoid and self._links(aid, owned):
                result.append((ranks[aid], aid, why.brief))
        return sorted(result)[:3]

    def advise(self, rows, hero, selected, items, preferences, live=None):
        # recommend() establishes completeness, a unique leader and a shared
        # rank scope. Never infer a winner from an incomplete or mixed group.
        if any(r.get("id") in SKILL_KEYS for r in rows):
            return rows
        scope_set = {r.get("rank_scope") for r in rows}
        valid = (len(scope_set) == 1
                 and ("hero_rarity" not in scope_set or len({r.get("rarity") for r in rows}) == 1)
                 and len(rows) in (3, 4) and sum(bool(r.get("preferred")) for r in rows) == 1
                 and len({r.get("id") for r in rows}) == len(rows)
                 and all(r.get("known", True) and r.get("id") and r.get("rank") and r.get("tier") for r in rows))
        snapshot = {**(live or {}), "items": items}
        gear = self._inventory(items)
        owned = set(selected) | set(snapshot.get("augments", ()))
        plan = self.planner.evaluate(hero, owned, snapshot)
        options = []
        for row in rows:
            aid = row.get("id")
            for field in ("note", "reason", "explanation", "conflict", "reroll", "caution"):
                row.pop(field, None)
            row["preferred"] = False
            if not aid:
                continue
            ranked = bool(row.get("tier") and row.get("rank"))
            if not ranked and not (row.get("known") and row.get("hero_name")):
                continue
            pref = preferences.get(aid)
            why = self._explain(aid, owned, gear, hero)
            if why.avoid or pref == "block":
                if not why.avoid:
                    why = Evidence("已屏蔽首选", "你在图鉴中屏蔽了这张卡的首选")
                row.update(note=why.note or why.brief, reason=why.brief, explanation=why.detail,
                           conflict=True, reroll=True)
                continue
            if not ranked:
                if why.brief:
                    row.update(reason=why.brief, explanation=why.detail)
                continue
            scope = "同稀有度" if row.get("rank_scope") == "hero_rarity" else "强化榜"
            ranking = f"本英雄{scope}第 {row['rank']} 名"
            short = why.brief or row.get("match") or ranking
            detail = why.detail or ranking
            note = why.note
            if not why.bonus and why.detail:
                detail = ranking + "，" + detail
            adjustment = why.bonus
            if why.caution:
                row["caution"] = True
                if aid in REQUIRES or aid in {"1156", "2141"}:
                    needed = 1
                    if aid == "1156":
                        needed = len({"3089", "3157"} - plan.inventory)
                    if aid == "2141":
                        needed = len({"3074", "3748", "6698"} - plan.inventory)
                    if needed > plan.space:
                        detail += "。剩余装备位不足，不建议拆掉成装做任务"
                        adjustment = -15
                    elif plan.phase >= 2:
                        detail += "。后期优先沿用已有出装"
                        adjustment = -plan.phase * (3 if needed > 1 or aid == "1152" else 1)
            elif aid not in REQUIRES and aid not in {"1156", "2141"}:
                path = plan.choice(aid)
                if path.detail:
                    detail += "。" + path.detail
                    if not why.bonus and (aid in {"1030", "1045"} or aid in plan.responses or not short):
                        short = path.badge
                    elif not why.bonus and path.shift > 0 and plan.formation and plan.lean == plan.route(aid):
                        short = plan.formation
                    # A route and a direct interaction can describe the same
                    # benefit. Count the strongest evidence once.
                    if not why.bonus or path.shift > why.bonus:
                        adjustment = path.shift
            if pref == "boost":
                note = "个人优先"
                detail = "你提高了它的优先级。" + detail
                if not why.caution and not why.bonus:
                    short = "已设置个人优先"
            elif pref == "star":
                note = "★ " + (note or "个人收藏")
                short = "★" + short if len(short) < 14 else short
            grade = row["tier"][0]
            weak = grade in "CD" and why.bonus < 10
            if weak:
                if not why.caution and not why.bonus:
                    short = ("★ " if pref == "star" else "") + "本英雄评级偏低"
                detail += f"。本英雄评级 {row['tier']}，可考虑重随"
            row.update(note=note, reason=short, explanation=detail, reroll=weak)
            if valid and not weak:
                # Bonuses represent a bounded rank adjustment, not win-rate
                # estimates. Avoid using a fixed 14 places on the shorter
                # same-rarity leaderboard.
                bonus = min(18, adjustment + (10 if pref == "boost" else 0))
                if row.get("rank_scope") == "hero_rarity":
                    bonus = (abs(bonus) + 2) // 3 * (-1 if bonus < 0 else 1)
                options.append((row["rank"] - bonus, row["rank"], row))
        if not options:
            return rows
        # A verified combo can bridge one grade, never two or more.
        grades = "SABCD"
        strongest = min(grades.index(r["tier"][0]) for _, _, r in options)
        options = [opt for opt in options if grades.index(opt[2]["tier"][0]) <= strongest + 1]
        options.sort(key=lambda opt: opt[:2])
        if len(options) == 1 or options[0][:2] != options[1][:2]:
            winner = options[0][2]
            winner["preferred"] = True
            higher = [r for r in rows if r["rank"] < winner["rank"] and not r.get("reroll")]
            if higher:
                rival = min(higher, key=lambda r: r["rank"])
                basis = "按你的偏好" if preferences.get(winner["id"]) == "boost" else "按本局搭配"
                winner["explanation"] += f"。{basis}优先于「{self._name(rival['id'])}」"
            if not winner["note"]:
                winner["note"] = "可选项中排名靠前"
        return rows
