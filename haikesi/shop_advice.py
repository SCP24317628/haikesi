"""Local estimates for a single purchase. Never buys, sells or edits shop files."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .match_plan import (MatchPlanner, canonical, _AP, _AD, _ARMOR_PEN, _BOOTS, _MAGIC_PEN,
                         _TEAR, _TRINKETS, _WOUNDS, fits_build)


_HYDRAS = ("3074", "3748", "6698")
_EXCLUSIVE = (_BOOTS, _ARMOR_PEN, _MAGIC_PEN,
              _TEAR, {"6673", "3053", "3156"},
              {"3078", "3100", "6662", "2510", "3508"})
_QUESTS = {"1361": ("艾卡西亚", ("3068", "6664"), "223069"),
           "1156": ("巫师帽", ("3089", "3157"), "228002"),
           "2141": ("终极九头蛇", _HYDRAS, "226668")}
_UPGRADES = {"1152": "3084", "1318": "3157", "1320": "6676", "1336": "3031",
             "1379": "124011", "1996": "3057", "2140": "3074", "2143": "6610",
             "2157": "6333", "3150": "4646"}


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
    for aid, item in _UPGRADES.items():
        if aid not in selected:
            continue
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


class ShopAdvisor:
    """Reuse patch-specific data. Per-tick calculations only read small ID lists."""
    def __init__(self, store, hero_id, guide):
        self.items = store.items()
        self.hero = hero_id
        self.planner = MatchPlanner(store, self.items)
        self.recipes = _recipes(store, self.items)
        self.plans = [[canonical(item.id) for item in row] for _, row in guide.sets]
        self.start = [canonical(item.id) for item in guide.start]
        builds = store.hero_detail(hero_id).get("builds", {})
        self.cores = [tuple(canonical(i) for i in r.get("items", ())) for r in builds.get("core", [])[:3]]
        self.core = list(dict.fromkeys(i for row in self.cores for i in row))

    def advise(self, live, selected):
        raw_gold = live.get("gold")
        gold = int(raw_gold) if type(raw_gold) in (float, int) and 0 <= raw_gold <= 1_000_000 else None
        owned = tuple(canonical(str(i)) for i in live.get("items", [])
                      if str(i).isdigit() and str(i) not in _TRINKETS)
        enemies = set(map(str, live.get("enemies", [])))
        selected = list(dict.fromkeys(map(str, [*selected, *live.get("augments", [])])))
        inventory = set(owned)
        build = self.planner.evaluate(self.hero, selected, live)
        tasks, note = _task(selected, inventory, enemies)
        for _, needed, reward in _QUESTS.values():
            if reward in inventory:
                inventory.update(needed)
        if gold is None and not owned and not enemies and not note and not (build.priority or build.counter):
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
            gear = set(row)
            return (len(gear & inventory), max((invested(i) for i in row), default=0),
                    build.priority in gear, len(gear & set(tasks)))

        index = max(range(len(self.plans)), key=lambda n: score(self.plans[n]))
        plan = self.plans[index]
        ordinary = list(dict.fromkeys([i for i in self.core if i in plan] + plan))
        priority = build.priority
        response = build.counter
        covered = any(set(map(canonical, slots)) & _WOUNDS for slots in live.get("ally_items", ()))
        counter = ""
        if response:
            counter = build.counter_reason + " · " + self.items[response]["name"]

        def compatible(i):
            if not i or i in inventory or not steps(i):
                return False
            if not fits_build(i, inventory, build.phase, invested(i) >= 800):
                return False
            tags = self.planner.stats.get(i, ())
            if i != response and i not in tasks and not invested(i):
                if build.damage == "ap" and "Damage" in tags and "SpellDamage" not in tags:
                    return False
                if build.damage == "ad" and "SpellDamage" in tags and "Damage" not in tags:
                    return False
            if i in _WOUNDS and covered and not invested(i):
                return False
            return True

        remaining = [i for i in ordinary if compatible(i)]
        remaining.sort(key=lambda i: (-invested(i), i in _BOOTS))
        # A new card is not a reason to rebuild late. Continue a partly
        # completed quest if there is room and an item already committed.
        quest_started = any(a in selected and any(i in inventory for i in needed)
                            for a, (_, needed, _) in _QUESTS.items())
        if tasks and (len(tasks) > build.space or build.phase >= 2 and not quest_started):
            tasks = [i for i in tasks if len(tasks) <= build.space and (i == priority or invested(i) >= 800)]
            if not tasks:
                note = "沿用成装 · 暂缓任务装"
        tasks = sorted((i for i in tasks if compatible(i)), key=lambda i: -invested(i))
        # If the player started a different viable core (e.g. Tear on
        # Ryze), include its near-finished item in the comparison too.
        invested_core = [i for i in self.core if invested(i) >= 1000 and compatible(i)]
        # The full builds and three-item cores come from separate samples.
        # Two purchases may match an AD core while all full builds are AP.
        matched_core = [i for row in self.cores if len(inventory.intersection(row)) >= 2
                        for i in row if compatible(i)]
        choices = tasks + [priority] + matched_core + remaining + invested_core
        if response and build.urgent:
            choices.insert(0, response)
        # Finish a substantial commitment before switching paths. An already
        # combined component counts once even if shared by both builds.
        if tasks and len(owned) >= 6 and not (response and build.urgent):
            choices = tasks
        candidates = list(dict.fromkeys(i for i in choices if compatible(i)))
        committed = [i for i in candidates if invested(i) >= 1000]
        if committed:
            best = max(committed, key=invested)
            if invested(best) - invested(candidates[0]) >= 800:
                candidates = [best] + [i for i in candidates if i != best]
        start = []
        # With an explicit route, buy a component of that route instead
        # of the baseline starter for a completely different build.
        if not inventory and gold is not None and gold <= 1500 and build.phase < 2 and not (priority and selected):
            start = [i for i in self.start if steps(i) and steps(i)[-1].cost <= gold]
            candidates = sorted(start, key=lambda i: -steps(i)[-1].cost) + candidates

        target = ""
        for iid in candidates:
            conflict = _conflict(iid, inventory, selected)
            if conflict:
                if not counter:
                    name = self.items.get(conflict, {}).get("name", "")
                    other = self.items.get(iid, {}).get("name", "")
                    counter = f"已有{name} · 跳过{other}"
                continue
            if len(owned) >= 6 and not any(s.used for s in steps(iid)):
                continue
            target = iid
            break

        if target and target == response:
            note = build.counter_reason
            counter = ""
        elif target in start and tasks:
            note = "出门后先做" + self.items[tasks[0]]["name"]
        elif target in start and priority:
            note = build.reason + " · 后续" + self.items[priority]["name"]
        elif target and target not in tasks:
            if target in committed and target != priority:
                note = "已有散件 · 先合成这件"
            elif target == priority and not note:
                note = build.stage + " · " + build.reason
            elif target in matched_core and not note:
                note = "已有两件 · 补齐核心装"
            elif note and tasks:
                note = ""
        if not counter:
            for iid in remaining:
                conflict = _conflict(iid, inventory, selected)
                if conflict and conflict in self.items:
                    counter = "已有" + self.items[conflict]["name"] + " · 跳过" + self.items[iid]["name"]
                    break
        if not target and len(owned) >= 6:
            note, counter = "", "装备栏已满 · 先检查合成空间"
        if target and target not in plan and target not in start:
            matches = [n for n, row in enumerate(self.plans) if target in row]
            index = max(matches, key=lambda n: score(self.plans[n]), default=-1)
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
