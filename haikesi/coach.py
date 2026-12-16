"""One team-chat message per manual request. Only current champion IDs are used."""
from __future__ import annotations

from functools import cache

from .draft_advice import primary_roles
from .match_plan import _AD, _AP, _DIVE, _HEAL_CARRY
from .quickplay import quickplay
from .report_lines import champion_name, _trusted_names
from .strategy import tags


_BENCH = "补位建议｜"
_FIGHT = "团战建议｜"
_PICK = "备选可拿"
_SOLO_DRAFT = _BENCH + "单人对局，无需为队友补位。优先选能快速清线、有自保手段的英雄。缺少位移时，留一手控制应对近身。"
_SOLO_MATCH = _FIGHT + "单人对局，先清后排兵再找换血机会。等对手交清线技能再压上，保留撤退路线。兵线进塔就回防，别追进草丛。"

# The three clauses describe the problem, the available substitution and its job.
# If the bench has no fit, give a plan for the current team instead.
_DRAFT = {
    "tank": ("缺少稳定前排，先手失败后难以接应", "优先补能开团的坦克",
             "先占侧草，等队友进射程再开，留一段控制反打",
             "原阵容先清线，等对方突进脱节再集火"),
    "ap": ("物理输出偏多，对方堆护甲收益高", "优先补魔法伤害",
           "先清线逼走位，等前排控住目标再补爆发",
           "原阵容集中火力，优先打能安全够到的脆皮"),
    "ad": ("魔法输出偏多，对方堆魔抗收益高", "优先补物理伤害",
           "法师先逼走位，物理输出跟进补伤害，别孤身追击",
           "原阵容分批交技能，避免第一轮打完被反扑"),
    "carry": ("阵容缺少持续火力，长时间团战容易断伤害", "优先补远程持续输出",
              "前排交替承伤，留一人护住射手，先打最近目标",
              "原阵容把控制错开，集中技能先减员再往前压"),
}
_KEEP = ("前排和输出都有，优先保留现有分工", "开团前先清线，确认队友能跟上再出手")
_ANCHORS = set("14 31 36 53 72 78 154 897".split())
_ENGAGE = set("12 14 20 32 33 53 54 57 72 89 111 113 154 516 526".split())
_DIVERS = _DIVE | {"895", "360", "92"}
_POKE = set("76 81 99 101 110 115 126 142 161 202 910".split())

# Reuse the teamfight half of the reviewed champion tips, only for the job
# it describes. A counter-engage tip must not be selected as an opener.
_LEAD = "526 111 497 518 154 72 131 150 14 240 79 19 15 43 133 41 103 235 7 81"
_PEEL = "12 78 90 64 44 223 902 1 4 27 31 37 69 113 268 897 910 498 350 10 26 203 62 96 119 18 711 895"
_FOLLOW = "3 85 777 234 360 122 63 161 29 6 8 92 876 246 42 13 5 39 800"


@cache
def _kit(ids):
    return {(h,): champion_name(h) + "，" + quickplay(h)[1] for h in ids.split()
            if champion_name(h) and quickplay(h)[1]}


# More specific combinations go first. Each rule requires every named champion.
_OPEN = {
    ("115", "202"): "吉格斯先用Q消耗，烬接W定住被炸中的人",
    ("32", "21"): "阿木木进场开大控住多人，厄运小姐接大招扫射",
    ("54", "157"): "墨菲特找角度击飞后排，亚索等击飞快结束再接大",
    ("54", "61"): "奥莉安娜先把球给墨菲特，等他击飞后再拉大",
    ("22", "51"): "艾希用大招定人，凯特琳立刻在目标脚下放夹子",
    ("516", "201"): "奥恩用大招封走位，布隆留在队友身前挡技能",
    ("89", "21"): "蕾欧娜用大招控住后排，厄运小姐从侧面开大",
    ("59", "68"): "嘉文四世用大招框人，兰博沿退路铺大招",
    ("25", "51"): "莫甘娜用Q禁锢后，凯特琳在目标脚下接夹子",
    ("267", "236"): "娜美先给卢锡安套E，等他打出减速再接水泡",
    ("142",): "佐伊侧面找气泡，睡到人先让她接满距离飞星",
    ("22",): "艾希先用E探侧草，等队友跟上再用大招抓落单",
    ("115",): "吉格斯先清线，用雷区封住对方后撤路线",
    ("147",): "萨勒芬妮站在队友身后，借队友延长大招距离",
    ("516",): "奥恩用大招逼走位，二段优先撞对方后排",
    ("201",): "布隆先用Q挂被动，队友普攻同一人打出眩晕",
    ("53",): "布里茨等兵线清掉再出钩，优先钩没有位移的输出",
    ("54",): "墨菲特从侧面威胁后排，等队友靠近再交大招",
    ("99",): "拉克丝用E封走位，等目标贴近边缘再出Q",
    ("101",): "泽拉斯先蓄Q逼走位，留E防对方近身",
    ("110",): "韦鲁斯先用Q消耗，等对方靠拢再用大招封路",
    ("51",): "凯特琳把夹子铺在草口，沿夹子一侧压进",
    ("202",): "烬先在侧草入口放陷阱，等队友打到人再接W",
    ("45",): "维迦用扭曲空间封退路，让队友从另一侧压上",
    ("68",): "兰博沿对方退路斜铺大招，把前后排分开",
    ("112",): "维克托用E清线，留重力场封住近身路线",
    ("57",): "茂凯先用树苗探草，从侧面放大招封退路",
    ("34",): "艾尼维亚用大招卡窄口，再用冰墙分割前后排",
    ("412",): "锤石从草边找钩，命中先看队友距离再决定跟进",
}
_SETUP = {
    "range": "先清线抢住侧草，远程队友斜着站，分两侧压血量",
    "front": "前排先占侧草，压到队友能跟上伤害的位置就停",
    "melee": "近战分两侧靠近兵线，先让一人试探，别同时进场",
}
# These are conditional instructions, never a claim that a spell is on cooldown.
_THREAT = {
    "zone": "分散站位躲兰博大招，别穿过维克托的重力场",
    "dive": "对面突进多，留控制等第一人贴身再反打",
    "heal": "对面回复强，集中爆发先减员，别分头消耗",
    "tank": "对面前排多，边退边打，别越过前排追人",
    "poke": "对面远程消耗强，分散站在兵线两侧躲技能",
    "hook": "隔着小兵防钩，等对方空钩再往前压",
    "shield": "先逼莫甘娜交黑盾，关键控制留给没盾的人",
    "malphite": "队友左右分散站位，别让墨菲特大招撞到多人",
    "reset": "残血先撤出战场，别给对方连续收割的机会",
    "wind": "先用小技能骗出亚索风墙，再绕开风墙集火",
    "timing": "等对方交掉关键控制，再从侧面切入",
    "spacing": "对方交位移前别追深，给第二轮技能留退路",
}
_FINISH = {
    ("164", "105"): "等关键控制交掉，卡蜜尔锁后排，菲兹跟进收割",
    ("98", "238"): "劫切后排时慎给大招，落地接嘲讽封退路",
    ("222",): "金克丝先打最近目标，触发被动再向前收割",
    ("67",): "薇恩贴着队友打前排，留E击退近身威胁",
    ("238",): "劫等对方交保命技能再切后排，留影子撤退",
    ("105",): "菲兹从侧面用大招找后排，留E躲控制",
    ("164",): "卡蜜尔等队友能跟上再用大招锁住后排",
    ("55",): "卡特琳娜等打断技能交完再进场开大收割",
    ("11",): "易等第一轮控制交完再进场，留Q躲关键技能",
}
_PROTECT = {
    ("98",): "慎留嘲讽接应被集火的队友，开剑阵挡普攻",
    ("40",): "迦娜留大招吹走突进，等队友拉开再回头打",
    ("117",): "璐璐把变羊留给切入者，大招保被集火的队友",
    ("16",): "索拉卡把沉默放在被切的队友脚下，封住追击路线",
    ("25",): "莫甘娜用黑盾保被盯上的队友，等控制落空再反打",
}
_CLOSE = {
    "dive": "先集火脱节的突进，等后排站稳再向前推",
    "front": "第一人扛住爆发，第二人等对方交位移再跟进",
    "range": "先打能安全够到的目标，退到下一波兵线再接团",
    "protect": "留一人接应后排，集火最近目标，别让前后排脱节",
    "melee": "等对方交出控制，第二批再进场围住同一目标",
}


def _skill(team, fallback, *sources):
    return next((text for rules in sources for ids, text in rules.items() if team.issuperset(ids)), fallback)


def _draft_hint(team, bench, roles, traits, front, opener):
    ad, ap = len(team & _AD), len(team & _AP)
    majority = len(team) // 2 + 1
    if not front:
        gap = "tank"
    elif len(front) >= 3 and not any(roles[h] in ("mage", "marksman") for h in team):
        gap = "carry"
    elif ad >= majority and ap <= 1:
        gap = "ap"
    elif ap >= majority and ad <= 1:
        gap = "ad"
    elif sum(roles[h] == "support" for h in team) >= majority and not (team & (_AD | _AP)):
        gap = "carry"
    else:
        return (*_KEEP, opener)

    problem, advice, job, fallback = _DRAFT[gap]
    for h in bench:
        if h in team or h not in roles or not champion_name(h):
            continue
        if (gap == "tank" and h in _ENGAGE
                or gap == "ap" and h in _AP and "mage" in traits.get(h, ())
                or gap == "ad" and h in _AD and roles[h] in ("fighter", "marksman")
                or gap == "carry" and roles[h] == "marksman"):
            return problem, f"{advice}，{_PICK}{champion_name(h)}", job
    return problem, advice, fallback


def _threat(enemies, roles, front):
    # A partial or duplicate roster must never turn into an opponent-specific claim.
    fallback = "timing" if front else "spacing"
    team = set(enemies)
    if (len(enemies) != 5 or len(team) != 5 or not team.issubset(roles)
            or not all(champion_name(h) for h in team)):
        return fallback
    if {"68", "112"} <= team:
        return "zone"
    if len(team & _DIVERS) >= 2:
        return "dive"
    if len(team & _HEAL_CARRY) >= 2:
        return "heal"
    if sum(roles[h] == "tank" or h in _ANCHORS for h in team) >= 2:
        return "tank"
    if len(team & _POKE) >= 2:
        return "poke"
    for ids, key in (({"53", "412", "111", "555"}, "hook"), ({"25"}, "shield"),
                     ({"54"}, "malphite"), ({"11", "55", "222", "234"}, "reset"),
                     ({"157"}, "wind")):
        if team & ids:
            return key
    return fallback


def _line(prefix, parts):
    return prefix + "。".join(parts) + "。"


def _fits(text):
    return (isinstance(text, str) and 0 < len(text) <= 120 and text.isprintable()
            and len(text.encode("utf-8")) <= 235 and len(text.encode("utf-16-le")) <= 240)


def valid_coach_lines(text, *, draft=False):
    """Allow only a complete three-sentence hint from this phase's phrasebook."""
    prefix = _BENCH if draft else _FIGHT
    if not _fits(text) or not text.startswith(prefix) or not text.endswith("。"):
        return False
    if text == (_SOLO_DRAFT if draft else _SOLO_MATCH):
        return True
    parts = text[len(prefix):-1].split("。")
    if len(parts) != 3:
        return False
    first, second, last = parts
    openings = (*_OPEN.values(), *_SETUP.values(), *_kit(_LEAD).values())
    if not draft:
        return (first in openings and second in _THREAT.values()
                and any(last in rules.values() for rules in (
                    _FINISH, _CLOSE, _PROTECT, _kit(_PEEL), _kit(_FOLLOW))))
    if (first, second) == _KEEP:
        return last in openings
    for problem, advice, job, fallback in _DRAFT.values():
        if first != problem:
            continue
        if second == advice:
            return last == fallback
        start = advice + "，" + _PICK
        return last == job and second.startswith(start) and second[len(start):] in _trusted_names().values()
    return False


def valid_coach_line(line):
    """Only complete in-game messages may reach the clipboard."""
    return valid_coach_lines(line)


def format_coach(hero_ids, store, *, draft=False, bench=(), enemies=()):
    team = set(hero_ids)
    roles = primary_roles(store)
    if (not 1 <= len(team) <= 5 or len(team) != len(hero_ids) or not team.issubset(roles)
            or not all(champion_name(h) for h in team)):
        raise ValueError("请等己方英雄选定后再试")
    if len(team) == 1:
        return _SOLO_DRAFT if draft else _SOLO_MATCH

    front = {h for h in team if roles[h] == "tank" or h in _ANCHORS}
    ranged = any(roles[h] in ("mage", "marksman", "support") and h not in front for h in team)
    setup = "front" if front else "range" if ranged else "melee"
    opener = _skill(team, _SETUP[setup], _OPEN, _kit(_LEAD))
    if draft:
        traits = tags(store, "heroes", "hero", "heroId", "roles")
        parts = _draft_hint(team, bench, roles, traits, front, opener)
        return _line(_BENCH, parts)

    threat = _threat(enemies, roles, front)
    close = "protect" if front and ranged else setup
    if threat == "dive" and ranged:
        # Peeling takes priority over committing the entire team to a dive.
        closing = _skill(team, _CLOSE["dive"], _PROTECT, _kit(_PEEL))
    else:
        closing = _skill(team, _CLOSE[close], _FINISH, _kit(_FOLLOW), _PROTECT, _kit(_PEEL))
    return _line(_FIGHT, (opener, _THREAT[threat], closing))
