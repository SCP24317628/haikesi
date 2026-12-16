"""Local champion-select suggestions, kept separate from the official grades."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass


ROLES = {"tank": "坦克", "fighter": "战士", "marksman": "射手", "mage": "法师",
         "support": "辅助", "assassin": "刺客"}
# Only these cards actually grant keystones in Mayhem. They are rolled in game.
KEYSTONES = {
    "1038": ("先攻", "黑暗收割", "先手消耗，收割残血"),
    "1079": ("致命节奏", "征服者", "持续普攻，叠满再追击"),
    "1149": ("余震", "冰川增幅", "定身触发双抗和减速"),
}


def keystone_hint(detail, cards):
    ranked = []
    for row in detail.get("augments", ()):
        aid = row.get("id")
        rank, tier = row.get("overall_rank"), row.get("overall_tier")
        card = cards.get(aid, {})
        if aid not in KEYSTONES or not card.get("name") or type(rank) is not int or rank < 1 or not tier:
            continue
        a, b, tip = KEYSTONES[aid]
        if not all(k in (card.get("desc") or "") for k in (a, b)):
            continue
        ranked.append((rank, tier, card["name"], a, b, tip))
    if not ranked:
        return ""
    rank, tier, name, a, b, tip = min(ranked)
    if tier[0] in "CD":
        return f"{name}（{tier}）在本英雄榜排名偏低，不必专门重随"
    return f"{name}（{tier}） · {a} + {b}，{tip}"


def primary_roles(store):
    raw = store._resource("heroes").get("raw")
    rows = raw.get("hero") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return {}
    return {str(row["heroId"]): row["roles"][0] for row in rows
            if isinstance(row, dict) and "heroId" in row and isinstance(row.get("roles"), list)
            and row["roles"] and isinstance(row["roles"][0], str) and row["roles"][0] in ROLES}


@dataclass(frozen=True)
class Fit:
    score: int
    reason: str
    partner: str = ""


def lineup(team, bench, local, roles, partners):
    """Evaluate keeping the current hero and each substitution against the SAME four allies."""
    if len(team) != 5 or local not in team or any(i not in roles for i in team):
        return {}
    allies = [i for i in team if i != local]
    counts = Counter(roles[i] for i in allies)
    fits = {}
    for hid in (local, *bench):
        if hid not in roles:
            continue
        role = roles[hid]
        if counts[role] >= 2:
            score, why = -3, f"队友已有 {counts[role]} 名{ROLES[role]}"
        elif not counts[role] and role in ("tank", "marksman", "mage", "support"):
            score, why = {"tank": (5, "补坦克前排"), "marksman": (3, "补射手持续输出"),
                          "mage": (3, "补法师"), "support": (2, "补辅助")}[role]
        elif role == "fighter" and not counts["tank"] and not counts["fighter"]:
            score, why = 2, "补近战，仍缺坦克"
        else:
            score, why = 0, "同定位已有队友" if counts[role] else "增加阵容选择"
        partner = next((i for i in partners.get(hid, ()) if i in allies), "")
        if partner:
            score += 1
        fits[hid] = Fit(score, why, partner)
    return fits


def bench_order(bench, fits, ranks):
    if not fits:
        return bench
    return tuple(sorted(bench, key=lambda i: (-fits[i].score if i in fits else 99,
                                               ranks.get(i, {}).get("rank") or 100000)))
