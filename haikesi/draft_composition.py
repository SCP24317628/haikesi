"""Short draft chat hints from the five champions, independent of player history."""
from __future__ import annotations

from .draft_advice import primary_roles
from .match_plan import _AD, _AP
from .strategy import tags


def analyze(hero_ids: list[str], store) -> tuple[str, str]:
    """Describe likely gaps before anyone has items. Never score or reorder players."""
    team = {str(h) for h in hero_ids if h and str(h) != "0"}
    if len(hero_ids) != 5 or len(team) != 5:
        return "阵容尚未确定", "等五人选好英雄再看搭配"
    roles = primary_roles(store) if callable(getattr(store, "_resource", None)) else {}
    if not team.issubset(roles):
        return "部分英雄定位未知", "等英雄资料齐全再看搭配"

    # A fighter's secondary tank tag indicates a possible off-tank. Counting
    # every fighter as a tank would treat Yasuo and Master Yi as a frontline.
    traits = tags(store, "heroes", "hero", "heroId", "roles")
    frontline = {h for h in team if "tank" in traits.get(h, ())}
    tanks = sum(roles[h] in ("tank", "support") for h in frontline)
    if not frontline:
        front = "缺少坦克前排"
    elif not tanks:
        front = "前排靠战士"
    elif len(frontline) == 1:
        front = "单人前排"
    else:
        front = "前排充足"

    # Use the same conservative defaults as the rest of the app. Flexible
    # carries (e.g. Kai'Sa and Varus) do not count towards either majority.
    physical = len(team & _AD)
    magic = len(team & _AP)
    if physical >= 3 and magic <= 1:
        return front + "，物理输出偏多", (
            "可考虑补充持续魔法伤害" if tanks else "可考虑补能打魔法伤害的坦克")
    if magic >= 3 and physical <= 1:
        return front + "，魔法输出偏多", (
            "可考虑补充持续物理伤害" if tanks else "可考虑补能打物理伤害的前排")
    if sum(roles[h] == "support" for h in team) >= 3:
        return front + "，辅助较多", "可考虑补持续输出的射手或法师"
    if len(frontline) >= 3:
        return "前排较多", "可考虑补远程持续输出"
    if not tanks:
        return front, "可考虑补带控制的坦克"
    if physical and magic:
        return front + "，物理魔法兼有", "可保留现有搭配，注意保护后排"
    return front, "可根据队友出装补足伤害类型"
