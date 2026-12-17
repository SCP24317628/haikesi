"""Shared, deterministic recommendations for the current build and both teams."""
from __future__ import annotations

from dataclasses import dataclass, field

from .data import TEAR_UPGRADES
from .draft_advice import primary_roles


# A transformed item occupies its original place in a build. Do not ask for a
# second tear item, second pair of boots or another quest ingredient.
_TRANSFORMS = {**{iid: base for iid, (base, _) in TEAR_UPGRADES.items()},
               "2421": "2420", "3168": "3008", "3170": "3009", "3171": "3158",
               "3172": "3006", "3173": "3111", "3174": "3047", "3175": "3020"}
_BOOTS = frozenset("3006 3008 3009 3020 3047 3111 3158".split())
_TRINKETS = frozenset({"3340", "3363", "3364", "2052"})
_HEAL = set("8 16 19 20 23 36 37 44 50 57 75 76 77 83 106 122 141 147 154 223 233 235 266 267 350 420 517 902".split())
_SHIELD = set("40 43 61 99 117 147 223 350 412 427 497 888 902".split())
_AP = set("1 3 4 7 8 9 13 17 25 26 27 28 30 34 38 43 45 50 55 60 61 63 68 69 74 76 82 84 85 90 99 101 103 105 112 115 127 131 134 136 142 143 147 161 163 245 268 517 518 711 800 805 876 887 893 910".split())
_AD = set("2 5 6 11 15 18 21 22 23 24 29 39 41 51 56 58 62 64 67 80 86 91 92 104 107 114 119 120 121 122 126 133 141 157 164 166 200 202 203 221 222 233 234 235 236 238 240 246 254 266 360 420 429 498 523 555 777 799 804 875 895 901 904 950".split())


def canonical(iid):
    # The mode-specific copies of normal items occupy the same build slot.
    # Keep unique quest rewards (e.g. 223069 and 228002) separate.
    iid = str(iid)
    if len(iid) == 6 and iid.startswith("22") and iid[2:] in _STANDARD:
        iid = iid[2:]
    return _TRANSFORMS.get(iid, iid)


_WOUNDS = {"6609", "3033", "3165", "3075", "3123", "3916", "3076"}
_ARMOR_PEN = {"3302", "3036", "3033", "6694", "3071"}
_MAGIC_PEN = {"3135", "3137", "8010"}
_DIVE = set("5 7 11 24 28 38 39 55 56 62 64 84 91 105 107 120 121 131 141 154 164 238 245 254 517 555 777 799 950".split())
_HEAL_CARRY = {"16", "36", "50", "266", "350", "8", "37", "154"}
# Anchor items distinguish builds. A single generic stat on an item or
# a pair of boots must never be mistaken for a committed direction.
_ANCHORS = {
    "burn": {"2503", "6653"},
    "power": {"3089", "6655", "4645", "4646", "3003", "3118", "4628", "3100"},
    "crit": {"3031", "3032", "3036", "6676", "3094", "3508", "3046", "3085"},
    "hit": {"3153", "3124", "3115", "6672", "3087", "3091"},
    "front": {"3084", "3083", "3068", "6664", "2502", "6665", "3143", "4401", "3065", "3075", "2504"},
    "assassin": {"126697", "6696", "6699", "6698", "6694", "3142", "3814", "6695"},
    "fighter": {"3078", "6333", "3074", "2517", "3053", "3161", "6610", "3748", "6631", "6692", "3071"},
    "heal": {"6617", "3504", "3107", "6616", "6621", "4005", "2526"},
}
_NAMES = {"burn": "双灼烧", "power": "法强急速", "crit": "暴击输出",
          "hit": "攻速特效", "front": "前排承伤", "heal": "治疗护盾", "fighter": "战士续战", "assassin": "穿甲爆发"}
_BADGES = {"burn": "双灼烧 · 火炬＋兰德里", "power": "法强急速 · 堆法强减冷却",
           "crit": "暴击输出 · 补暴击率", "hit": "攻速特效 · 持续普攻",
           "front": "前排承伤 · 堆血补双抗", "heal": "治疗护盾 · 保住后排",
           "fighter": "战士续战 · 贴身打第二轮", "assassin": "穿甲爆发 · 切入后排"}
_CARD_PATHS = {
    "burn": {"1045"},
    "power": {"1030", "1097", "1390", "3094", "1156", "3150"},
    "crit": {"1047", "1077", "1328", "1336", "3018"},
    "hit": {"1022", "1079", "1081", "1087", "1225", "1051", "2009", "2010"},
    "front": {"1041", "1152", "1181", "1353", "1319", "3264", "3265", "2139"},
    "assassin": {"3063", "2083"},
    "fighter": {"2140", "2143", "2157", "2141"},
    "heal": {"1037", "1095", "1118", "3149", "3163", "2104", "1141"},
}
_LATE_STARTERS = {"3084", "2503", "6655", "6657", "3003", "3004", "3119", "3032", "126697"}
_CRIT_ITEMS = _ANCHORS["crit"] | {"3033", "6673", "6675"}
_MANA_FIRST = {"2503", "6655", "3118", "6657"}
_TEAR = {base for base, _ in TEAR_UPGRADES.values()}
_PATHS = {
    "burn": ("2503", "6653", "3089"),
    "power": ("6655", "3089", "4645"),
    "crit": ("3032", "3031", "3036"),
    "hit": ("3153", "3124", "6672"),
    "front": ("3084", "2502", "3065"),
    "assassin": (),
    "fighter": (),
    "heal": ("6617", "3107", "3504"),
}


_STANDARD = (set().union(*_ANCHORS.values(), _WOUNDS, _ARMOR_PEN, _MAGIC_PEN, _MANA_FIRST,
                         _BOOTS, _TRANSFORMS, {"3157", "3102", "3156", "6695", "3110", "6673", "2510"}))


def progress(level, seconds):
    return max(sum((level or 0) >= v for v in (7, 11, 15)),
               sum((seconds or 0) >= v for v in (300, 600, 900)))


def fits_build(i, owned, phase, invested=False):
    if i in owned or i in _MANA_FIRST and owned & (_MANA_FIRST | {"3003"}):
        return False
    if i in _TEAR and owned & _TEAR:
        return False
    if invested or i in _TEAR and "3070" in owned:
        return True
    if i in _CRIT_ITEMS and len(_CRIT_ITEMS & owned) >= 4:
        return False
    return not (phase >= 2 and i in _LATE_STARTERS)


@dataclass(frozen=True)
class Choice:
    badge: str = ""
    detail: str = ""
    shift: int = 0


@dataclass(frozen=True)
class Plan:
    phase: int
    completed: int
    space: int
    inventory: frozenset
    paths: dict
    active: str
    priority: str
    reason: str
    counter: str
    counter_reason: str
    urgent: bool
    formation: str
    lean: str
    responses: dict
    damage: str
    items: dict = field(repr=False)

    @property
    def stage(self):
        return ("路线可选", "围绕首件", "沿用核心", "后期补强")[self.phase]

    def route(self, aid):
        if aid == "1092" and "burn" in self.paths:
            return "burn"
        if aid in {"1048", "3123", "1092"} and "crit" in self.paths:
            return "crit"
        return next((k for k, cards in _CARD_PATHS.items() if aid in cards and k in self.paths), "")

    def choice(self, aid):
        if aid in self.responses:
            return self.responses[aid]
        key = self.route(aid)
        if not key:
            return Choice()
        first = self.paths[key][:2]
        title, badge = _NAMES[key], _BADGES[key]
        if key == "power" and aid != "1030":
            title, badge = "法强输出", "法强输出 · 补法强"
        missing = [i for i in first if fits_build(i, self.inventory, self.phase)]
        if key == "burn" and "2503" not in {*missing, *self.inventory}:
            title, badge = "持续灼烧", "保留首件，可补兰德里" if self.completed else "持续灼烧 · 补兰德里"
        if key == "power" and aid == "1030" and "2503" in self.inventory:
            badge = "沿用火炬，法强转急速"
        if self.phase >= 2 and (self.damage == "ap" and key in {"crit", "assassin", "fighter"}
                                or self.damage == "ad" and key in {"power", "burn"}):
            return Choice("沿用现有输出装", "这张卡的常见出装与已有装备方向不同，先看即时收益", -self.phase * 2)
        if self.space == 0:
            return Choice("装备成型，看即时收益", "装备栏已成型，只看当前装备能提供的收益")
        supported = bool(self.inventory & _ANCHORS[key])
        if self.phase >= 2 and not self.inventory:
            return Choice("后期看即时收益", "暂未读到装备，不建议在后期为这张卡换路线")
        if self.phase >= 2 and not supported:
            if key == "burn":
                note = "炼狱导管自身就能灼烧" if aid == "1045" else "先看现有的持续伤害和装备效果"
                return Choice("保留成装，不强转双灼烧", note + "，不必为它改出双灼烧", -self.phase * 2)
            if key == "power" and self.inventory & _ANCHORS["burn"]:
                if aid == "1030":
                    return Choice("现有法强也能换急速", "沿用灼烧装的法强，有空位再补大帽")
                return Choice("沿用现有法系装", "保留灼烧装，有空位再补法强")
            return Choice("以现有装备为主", "看这张卡的即时收益，不为它重做装备", -self.phase * 2)
        shift = (7, 4, 2, 0)[self.phase] if key == self.lean else 0
        if supported and self.active == key:
            shift = max(shift, (0, 3, 5, 6)[self.phase])
        if self.phase < 2 and len(missing) == 2 and self.space >= 2:
            note = f"{title}可走" + " → ".join(self.items[i]["name"] for i in missing)
        elif missing:
            note = "沿用现有装备，可补" + self.items[missing[0]]["name"]
        else:
            note = "现有装备已支持这条路线" if supported else "不必专门换装"
        if key == self.lean and self.formation:
            note += "。" + self.formation
        return Choice(badge, note, shift)


class MatchPlanner:
    """Reuse static data and one champion's reference builds across observations."""
    def __init__(self, store, items):
        self.store, self.items = store, items
        self.roles = primary_roles(store) if callable(getattr(store, "_resource", None)) else {}
        self.stats = {}
        if self.roles:
            raw = store._resource("items").get("raw") or {}
            for row in raw.get("items", ()) if isinstance(raw, dict) else ():
                if isinstance(row, dict) and isinstance(row.get("types"), list):
                    self.stats[str(row.get("itemId"))] = frozenset(t for t in row["types"] if isinstance(t, str))
        self._build_key, self._builds = None, ()

    def _build(self, hero):
        if hero not in self.roles:
            return ()
        key = hero, (self.store.metadata("hero_" + hero).get("sha256")
                     if hasattr(self.store, "metadata") else None)
        if self._build_key != key:
            builds = self.store.hero_detail(hero).get("builds", {})
            self._builds = tuple(tuple(canonical(i) for i in row.get("items", ()) if canonical(i) in self.items)
                                 for kind in ("core", "full") for row in builds.get(kind, ())[:3])
            self._build_key = key
        return self._builds

    def _paths(self, hero, inventory):
        builds = self._build(hero)
        if not builds:
            return {}
        common = set().union(*builds)
        role = self.roles.get(hero)
        paths = {}
        for key, base in _PATHS.items():
            # An archetype must be supported by a coherent build, not by a
            # secondary role tag or one shared item across unrelated builds.
            anchors = _ANCHORS[key]
            possible = any(len(anchors.intersection(row)) >= 2 for row in builds)
            if key == "power":
                possible |= role == "mage" and "3089" in common
            if key == "burn":
                possible = "6653" in common and ("2503" in common or role == "mage" or "3116" in common)
            if key == "assassin" and role != "assassin" and hero not in _AD:
                possible = False
            if key == "fighter" and role not in {"fighter", "assassin"}:
                possible = False
            if key == "front" and role == "support" and "3084" not in common:
                possible = False
            if not possible and len(anchors & inventory) < 2:
                continue
            if key == "burn" and "2503" not in common | inventory:
                base = ("6653", "3089" if "3089" in common else "3116")
            elif key == "power":
                first = next((i for i in base if i in _MANA_FIRST and i in common), None)
                if not first:
                    first = next((i for row in builds for i in row if i in _MANA_FIRST), None)
                tear = "3003" if "3070" in inventory and "6657" in inventory else None
                base = tuple(i for i in (tear, first, "3089", "4645") if i in common or i in inventory)
                base += tuple(i for row in builds for i in row if i in anchors)
            elif key not in ("power", "burn"):
                # Use an actual core as the starting order where possible.
                best = max(builds, key=lambda row: min(2, len(anchors.intersection(row))))
                base = tuple(i for i in best if i in anchors) + tuple(i for i in base if i in common)
                base += tuple(i for row in builds for i in row if i in anchors)
            valid = tuple(dict.fromkeys(i for i in base if i in self.items))
            if len(valid) >= 2:
                paths[key] = valid
        return paths

    def _side(self, live, names, gear):
        ids = live.get(names, ())
        slots = live.get(gear, ())
        return [(hid, {canonical(i) for i in slots[n]} if n < len(slots) else set())
                for n, hid in enumerate(ids) if hid in self.roles]

    def _finished(self, bag):
        return {i for i in bag if i not in _BOOTS and (self.items.get(i, {}).get("price") or 0) >= 2000}

    def _front(self, hero, bag):
        if len(bag & _ANCHORS["front"]) >= 2:
            return True
        return self.roles[hero] == "tank" and len(bag & (_ANCHORS["power"] | _ANCHORS["burn"])) < 2

    def _gear_damage(self, bag):
        # Convert a champion's default only with evidence from completed items.
        stats = [self.stats.get(i, ()) for i in self._finished(bag)]
        ap = sum("SpellDamage" in tags for tags in stats)
        ad = sum("Damage" in tags for tags in stats)
        if abs(ap - ad) >= 2:
            return "ap" if ap > ad else "ad"
        return ""

    def _damage(self, hero, bag):
        return self._gear_damage(bag) or ("ap" if hero in _AP else "ad" if hero in _AD else "")

    def evaluate(self, hero, selected, live):
        selected = set(selected) | set(live.get("augments", ()))
        inventory = frozenset(canonical(i) for i in live.get("items", ()) if str(i) not in _TRINKETS)
        done = self._finished(inventory)
        # Leave room for combining components. Never plan to sell completed gear.
        space = max(0, 6 - len(done | (inventory & _BOOTS)))
        phase = min(3, max(len(selected), len(done), progress(live.get("level"), live.get("game_time"))))
        paths = self._paths(hero, inventory)
        allies = self._side(live, "allies", "ally_items")
        enemies = self._side(live, "enemies", "enemy_items")
        tanks = sum(self._front(h, bag) for h, bag in enemies)
        dive = sum(h in _DIVE or self.roles[h] == "assassin" for h, _ in enemies)
        allied_front = sum(self._front(h, b) for h, b in allies)
        exposed = len(allies) == 4 and not allied_front and not any(self.roles[h] == "fighter" for h, _ in allies)
        support = sum(self.roles[h] == "marksman" for h, _ in allies)
        lean, formation = "", ""
        if exposed and dive >= 2:
            formation = "己方缺前排，敌方突进多"
            if "front" in paths:
                lean = "front"
        elif support >= 2 and "heal" in paths:
            lean, formation = "heal", "己方射手多，优先保后排"
        elif tanks >= 2:
            lean = next((k for k in ("burn", "hit") if k in paths), "")
            formation = "敌方前排多，适合持续输出"
        elif allied_front >= 2:
            formation = "队友前排充足，可补输出"
            lean = next((k for k in ("power", "crit", "hit") if k in paths), "")
        elif exposed and "front" in paths:
            lean, formation = "front", "己方缺前排，可补承伤"

        def strength(key):
            count = len(_ANCHORS[key] & inventory)
            picks = len(_CARD_PATHS[key] & selected)
            if key == "power" and "1206" in selected:
                picks = 0
            if key == "hit" and selected.intersection({"2018", "3018"}):
                picks = 0
            if key == "burn" and "1092" in selected and "crit" not in paths:
                picks += 1
            if key == "crit" and selected & {"1048", "3123"}:
                picks += 1
            if phase >= 2 and not count:
                picks = 0
            return (count * (2 + phase) + min(2, picks) * (5 - phase)
                    + (2 if lean == key and phase <= 1 else 0))

        active = max(paths, key=strength, default="")
        if active and not strength(active):
            active = ""
        # An on-hit build may be dealing mostly magic damage. Prefer the
        # champion's AP core when the player's purchases confirm that variant.
        damage = self._gear_damage(inventory)
        if active in {"hit", "fighter", "crit", "assassin"} and damage == "ap":
            active = "power" if "power" in paths else ""
        if active in {"power", "burn"} and damage == "ad":
            active = next((k for k in ("crit", "hit", "fighter", "assassin") if k in paths and inventory & _ANCHORS[k]), "")
        priority = reason = ""
        if active and space:
            for i in paths[active]:
                if not fits_build(i, inventory, phase):
                    continue
                if (i in _ARMOR_PEN and inventory & _ARMOR_PEN or
                        i in _MAGIC_PEN and inventory & _MAGIC_PEN):
                    continue
                priority = i
                reason = _NAMES[active] if active != "power" or "1030" in selected else "法强输出"
                if active == "burn" and "2503" not in inventory and i != "2503":
                    reason = "持续灼烧"
                break
        damage_types = [self._damage(h, b) for h, b in enemies]
        magic, physical = damage_types.count("ap"), damage_types.count("ad")

        def stack(tag):
            return sum(any(tag in self.stats.get(i, ()) for i in self._finished(b)) for _, b in enemies)

        mr, armor = stack("SpellBlock"), stack("Armor")
        responses = {}
        if magic >= 3:
            responses["3264"] = Choice("敌方法伤多，补魔抗", "对面法伤威胁多，可进一步放大额外魔抗", 6)
        if physical >= 3:
            responses["3265"] = Choice("敌方物伤多，补护甲", "对面物伤威胁多，可进一步放大额外护甲", 6)
        if exposed and dive >= 2:
            responses["1034"] = Choice("缺前排，挡先手技能", "队友缺前排，用法术护盾防对方先手切入", 5)
            responses["1333"] = Choice("突进多，留加速撤退", "敌方突进多，残血靠护盾和移速拉开距离", 5)
        if mr >= 2 or armor >= 2:
            responses["1028"] = Choice("持续打前排，削双抗", "多人出了抗性装，集中火力削减目标双抗", 5)
        magic_build = active in {"power", "burn"} or not active and self._damage(hero, inventory) == "ap"
        if mr >= 2 and magic_build or armor >= 2 and not magic_build:
            resist = "魔抗" if magic_build else "护甲"
            responses["1084"] = Choice("多人堆" + resist + "，补穿透", "已有多名对手买了" + resist + "装，穿透可以提高对应伤害", 6)
        counter, why, urgent = self._counter(hero, inventory, active, paths, allies, enemies,
                                             exposed and dive >= 2, tanks, magic, physical, mr, armor)
        urgent = urgent and (bool(done) or phase >= 2)
        if counter not in self.items or counter in inventory or not space:
            counter, why, urgent = "", "", False
        return Plan(phase, len(done), space, inventory, paths, active, priority, reason,
                    counter, why, urgent, formation, lean, responses, damage, self.items)

    def _counter(self, hero, bag, active, paths, allies, enemies, exposed, tanks, magic, physical, mr, armor):
        role = self.roles.get(hero)
        if not role:
            return "", "", False
        damage = self._damage(hero, bag)
        kind = active
        if not kind and self._gear_damage(bag) == "ap":
            kind = "power"
        if not kind and paths and set(paths) <= {"burn", "power"} and self._gear_damage(bag) != "ad":
            kind = "power"
        if not kind:
            if role == "tank" or set(paths) == {"front"}:
                kind = "front"
            elif role == "support" and "heal" in paths:
                kind = "heal"
            elif damage == "ap" or not damage and role == "mage":
                kind = "power"
            elif role == "marksman":
                kind = "crit"
            elif damage == "ad":
                kind = "fighter" if role == "fighter" else "assassin"
            else:
                return "", "", False
        mage = kind in {"power", "burn"}
        tank = kind == "front"
        healer = kind == "heal"
        pen = _MAGIC_PEN if mage else _ARMOR_PEN
        teammate_wounds = any(b & _WOUNDS for _, b in allies)
        heals = sum(h in _HEAL for h, _ in enemies)
        sustain = heals >= 2 or any(h in _HEAL_CARRY for h, _ in enemies)

        def penetration():
            if kind == "fighter":
                return "3071"
            if kind == "assassin":
                return "6694"
            return "3036"

        if exposed:
            if mage and not bag & {"3157", "228002"}:
                return "3157", "缺前排，留金身防切入", True
            if tank and physical >= 3 and not bag & {"3143", "3110", "2502"}:
                return "3143", "缺前排，补护甲扛突进", True
        if not tank and not healer and not bag & pen:
            if mage and mr >= 2:
                return "3135", "多人已出魔抗，补法穿", True
            if not mage and armor >= 2:
                if sustain and kind in {"crit", "hit"} and not teammate_wounds and not bag & _WOUNDS:
                    return "3033", "敌方有护甲和回复", True
                return penetration(), "多人已出护甲，补穿甲", True
        if sustain and not teammate_wounds and not bag & _WOUNDS:
            if tank and physical >= 2:
                return "3076", "回复多，挨普攻施加重伤", True
            if mage or healer:
                return "3916", "敌方回复强，补重伤", True
            if not tank:
                return "3123", "敌方回复强，补重伤", True
        if tank:
            if magic >= 3 and not bag & {"3065", "4401", "2504", "6664", "6665"}:
                return "4401", "敌方法伤偏多", True
            if physical >= 3 and not bag & {"3143", "3110", "3075", "3068", "2502", "6665"}:
                return "2502", "敌方物伤偏多", True
        if not tank and not healer and tanks >= 2:
            if mage and "6653" not in bag and "burn" in paths:
                return "6653", "前排多，按最大生命灼烧", True
            if not mage and not bag & pen:
                return penetration(), "敌方前排多，补穿甲", True
        if healer and sum(self.roles[h] == "marksman" for h, _ in allies) >= 2 and "3504" not in bag:
            return "3504", "队内多射手，香炉加攻速", True
        if not mage and not tank and not healer and sum(h in _SHIELD for h, _ in enemies) >= 2:
            if not any("6695" in b for _, b in allies) and self.roles.get(hero) == "assassin":
                return "6695", "敌方护盾多，考虑破盾", True
        if magic >= 3 and not bag & {"1033", "3111", "3102", "3065", "2504", "3156", "4401", "6664", "6665"}:
            return "1033", "敌方法伤偏多", False
        if physical >= 3 and not bag & {"1029", "3047", "3157", "3075", "3143", "3110", "2502", "3068", "6665"}:
            return "1029", "敌方物伤偏多", False
        return "", "", False
