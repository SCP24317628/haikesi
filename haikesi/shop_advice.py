"""Local estimates for a single purchase. Never buys, sells or edits shop files."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass


# A transformed item occupies its original place in a build. Do not ask for a
# second tear item, second pair of boots or another quest ingredient.
_TRANSFORMS = {"3040": "3003", "3042": "3004", "3121": "3119", "2530": "2526",
               "2421": "2420", "3168": "3008", "3170": "3009", "3171": "3158",
               "3172": "3006", "3173": "3111", "3174": "3047", "3175": "3020"}
_BOOTS = frozenset("3006 3008 3009 3020 3047 3111 3158".split())
_TRINKETS = frozenset({"3340", "3363", "3364", "2052"})
_HYDRAS = ("3074", "3748", "6698")
_EXCLUSIVE = (_BOOTS, {"3033", "3036", "6694", "3071"}, {"3135", "3137", "8010"},
              {"3003", "3004", "3119", "2526"}, {"6673", "3053", "3156"},
              {"3078", "3100", "6662", "2510", "3508"})
_QUESTS = {"1361": ("艾卡西亚", ("3068", "6664"), "223069"),
           "1156": ("巫师帽", ("3089", "3157"), "228002"),
           "2141": ("终极九头蛇", _HYDRAS, "226668")}
_UPGRADES = {"1152": "3084", "1318": "3157", "1320": "6676", "1336": "3031",
             "1379": "124011", "1996": "3057", "2140": "3074", "2143": "6610",
             "2157": "6333", "3150": "4646"}
_HEAL = set("8 16 19 20 23 36 37 44 50 57 75 76 77 83 106 122 141 147 154 223 233 235 266 267 350 420 517 902".split())
_SHIELD = set("40 43 61 99 117 147 223 350 412 427 497 888 902".split())
_AP = set("1 3 4 7 8 9 13 17 25 26 27 28 30 34 38 43 45 50 55 60 61 63 68 69 74 76 82 84 85 90 99 101 103 105 112 115 127 131 134 136 142 143 147 161 163 245 268 517 518 711 800 805 876 887 893 910".split())
_AD = set("2 5 6 11 15 18 21 22 23 24 29 39 41 51 56 58 62 64 67 80 86 91 92 104 107 114 119 120 121 122 126 133 141 157 164 166 200 202 203 221 222 233 234 235 236 238 240 246 254 266 360 420 429 498 523 555 777 799 804 875 895 901 904 950".split())


def canonical(iid):
    return _TRANSFORMS.get(iid, iid)


@dataclass(frozen=True)
class Advice:
    owned: tuple[str, ...] = ()
    gold: int | None = None
    target: str = ""
    buy: str = ""
    cost: int | None = None
    missing: int | None = None
    note: str = ""
    counter: str = ""
    plan: int = 0


@dataclass(frozen=True)
class Step:
    item: str
    cost: int
    used: int


def _recipes(store, items):
    # Tencent's parsed dictionary has total prices but not the recipe edges.
    # Reject inconsistent raw rows and validate the entire cost equation.
    resource = getattr(store, "_resource", None)
    env = resource("items") if callable(resource) else {}
    raw = env.get("raw") if isinstance(env, dict) else None
    rows = raw.get("items") if isinstance(raw, dict) else None
    recipes = {}
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        key = str(row.get("itemId"))
        parts = row.get("from")
        if not isinstance(parts, list) or len(parts) > 6 or key not in items:
            continue
        try:
            parts = tuple(map(str, parts))
            price = items[key]["price"]
            fee = int(row["price"])
            if (row.get("name") == items[key]["name"] and int(row["total"]) == price
                    and 0 <= fee <= price <= 20000 and price > 0
                    and sum(items[sub]["price"] for sub in parts) + fee == price):
                recipes[key] = parts
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
    return recipes


def purchase_steps(target, items, recipes, owned):
    """Unfilled nodes, paying once for each owned component (including duplicates)."""
    stock = Counter(owned)
    steps = []
    budget = 64

    def visit(iid, parents):
        nonlocal budget
        budget -= 1
        if budget < 0 or iid in parents or len(parents) > 7 or iid not in recipes:
            raise ValueError("Invalid recipe")
        price = items[iid]["price"]
        if stock[iid]:
            stock[iid] -= 1
            return price, 1
        credit = slots = 0
        for part in recipes[iid]:
            saved, used = visit(part, parents + (iid,))
            credit += saved
            slots += used
        steps.append(Step(iid, price - credit, slots))
        return credit, slots

    try:
        visit(target, ())
    except (ValueError, TypeError, KeyError):
        return []
    return steps


def _conflict(target, owned, selected):
    groups = list(_EXCLUSIVE)
    if "2141" not in selected:
        groups.append(_HYDRAS)
    if "1361" not in selected:
        groups.append(("3068", "6664"))
    return next((i for i in owned for group in groups if target != i and target in group and i in group), "")


def _task(selected, owned, enemies):
    magic = len(enemies & _AP) > len(enemies & _AD)
    aura = ("6664", "3068") if magic else ("3068", "6664")
    note = ""
    for aid in _QUESTS:
        if aid not in selected:
            continue
        name, needed, reward = _QUESTS[aid]
        if reward in owned or all(i in owned for i in needed):
            note = name + " · 材料已齐"
            continue
        remaining = [i for i in (aura if aid == "1361" else needed) if i not in owned]
        return remaining, f"{name}任务 · {len(needed)-len(remaining)}/{len(needed)}"
    if "1319" in selected and not owned.intersection((*aura, "223069")):
        return [aura[0]], "升级献祭 · 日炎或璀璨回响"
    for aid in selected:
        item = _UPGRADES.get(aid)
        if not item or item in owned:
            continue
        if item == "3157" and "228002" in owned or item == "3074" and "226668" in owned:
            continue
        if item == "3057" and owned.intersection(_EXCLUSIVE[-1]):
            continue
        return [item], "钢化你心 · 先做心之钢" if aid == "1152" else "已选强化 · 专属装备"
    if not note and "3081" in selected:
        note = "命运之武器 · 留意首件传说装"
    return [], note


def _counter(enemies, owned, plan):
    if enemies & _HEAL and not owned.intersection({"3033", "3165", "3075", "3123", "3916", "3076"}):
        if plan & {"3075", "3084", "3083", "2502", "6665"}:
            return "敌方有回复 · 可选棘刺背心"
        if plan & {"3089", "3118", "6653", "6655", "3504", "6617", "4005", "3135", "4645"}:
            return "敌方有回复 · 可选湮灭宝珠"
        return "敌方有回复 · 可选死刑宣告"
    if len(enemies & _SHIELD) >= 2 and plan & {"6676", "6694", "6696", "6699", "3142"} and "6695" not in owned:
        return "敌方多盾 · 可选巨蛇之牙"
    if len(enemies & _AP) >= 3 and not owned.intersection({"1033", "3111", "3102", "3065", "2504", "3156", "4401"}):
        return "敌方法伤偏多 · 可补抗魔斗篷"
    if len(enemies & _AD) >= 3 and not owned.intersection({"1029", "3047", "3157", "3075", "3143", "3110"}):
        return "敌方物伤偏多 · 可补布甲"
    return ""


class ShopAdvisor:
    """Reuse patch-specific data. Per-tick calculations only read small ID lists."""
    def __init__(self, store, hero_id, guide):
        self.items = store.items()
        self.recipes = _recipes(store, self.items)
        self.plans = [[canonical(item.id) for item in row] for _, row in guide.sets]
        self.start = [canonical(item.id) for item in guide.start]
        builds = store.hero_detail(hero_id).get("builds", {})
        self.core = [canonical(str(i)) for r in builds.get("core", [])[:3] for i in r.get("items", [])]

    def advise(self, live, selected):
        raw_gold = live.get("gold")
        gold = int(raw_gold) if type(raw_gold) in (float, int) and 0 <= raw_gold <= 1_000_000 else None
        owned = tuple(canonical(str(i)) for i in live.get("items", [])
                      if str(i).isdigit() and str(i) not in _TRINKETS)
        enemies = set(map(str, live.get("enemies", [])))
        selected = list(dict.fromkeys(map(str, [*selected, *live.get("augments", [])])))
        inventory = set(owned)
        tasks, note = _task(selected, inventory, enemies)
        for _, needed, reward in _QUESTS.values():
            if reward in inventory:
                inventory.update(needed)
        if gold is None and not owned and not enemies and not note:
            return None

        cache = {}

        def steps(iid):
            if iid not in cache:
                cache[iid] = purchase_steps(iid, self.items, self.recipes, owned)
            return cache[iid]

        def invested(iid):
            rows = steps(iid)
            return self.items[iid]["price"] - rows[-1].cost if rows else 0

        def score(row):
            return (len(set(row) & inventory), len(set(row) & set(tasks)),
                    max((invested(iid) for iid in row), default=0))

        index = max(range(len(self.plans)), key=lambda n: score(self.plans[n]))
        plan = self.plans[index]
        counter = _counter(enemies, inventory, set(plan))
        ordinary = list(dict.fromkeys([i for i in self.core if i in plan] + plan))
        remaining = [i for i in ordinary if i not in inventory and steps(i)]
        candidates = sorted(remaining, key=lambda i: (-invested(i), i in _BOOTS))
        if tasks:
            candidates = sorted(tasks, key=lambda i: -invested(i))
        elif not inventory and gold is not None and gold <= 1500:
            start = [i for i in self.start if steps(i) and steps(i)[-1].cost <= gold]
            candidates = sorted(start, key=lambda i: -steps(i)[-1].cost) + candidates

        target = ""
        for iid in candidates:
            conflict = _conflict(iid, inventory, selected)
            if conflict:
                name = self.items.get(conflict, {}).get("name", "")
                other = self.items.get(iid, {}).get("name", "")
                counter = f"已有{name} · 跳过{other}"
                continue
            if steps(iid):
                target = iid
                break
        base = dict(owned=owned, gold=gold, plan=index, target=target, note=note, counter=counter)
        if not target or gold is None:
            return Advice(**base)
        # Recipe order is post-order. A parent can consume a slot even when
        # inventory is full, but an unrelated component needs an empty slot.
        options = [s for s in steps(target) if s.cost > 0 and (len(owned) < 6 or s.used)]
        if not options:
            return Advice(**{**base, "counter": "装备栏已满 · 先检查合成空间"})
        affordable = [s for s in options if s.cost <= gold]
        if not affordable:
            return Advice(**base, missing=min(s.cost for s in options) - gold)
        choice = max(affordable, key=lambda s: (s.item == target, bool(s.used), s.cost))
        return Advice(**base, buy=choice.item, cost=choice.cost)
