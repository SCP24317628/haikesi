"""Pentakill encounter. The keys are Tencent IDs, the order is editorial."""
from __future__ import annotations

import json
from functools import lru_cache

from .runtime import resources


# Tencent kiwi_augments.json, GoH_PentakillAug_Q/W/E/R. 3176 has no skill.
SKILL_KEYS = {"3170": "Q", "3171": "W", "3172": "E", "3173": "R"}


@lru_cache(maxsize=2)
def _table(name: str) -> dict:
    try:
        table = json.loads((resources() / name).read_bytes())
        return table if isinstance(table, dict) else {}
    except (OSError, ValueError):
        # A missing optional lookup must not break ordinary augments or F7.
        return {}


def spell_names(hero_id) -> dict[str, str]:
    row = _table("spell_names.json").get(str(hero_id))
    if (isinstance(row, dict) and set(row) == set("QWER")
            and all(isinstance(v, str) and v.strip() for v in row.values())
            and len(set(row.values())) == 4):
        return row
    return {}


def priority_for(hero_id) -> tuple[str, str]:
    """Return QWE order and rationale. Never substitute ordinary leveling stats."""
    row = _table("pentakill_priorities.json").get(str(hero_id))
    if isinstance(row, dict):
        order, reason = row.get("order"), row.get("reason")
        if (isinstance(order, str) and sorted(order) == list("EQW")
                and isinstance(reason, str) and reason.strip() and spell_names(hero_id)):
            return order, reason
    return "", ""


def skill_recommendations(rows: list[dict], hero_id) -> None:
    """Interpret the whole offer before ranking. R is outside the QWE comparison."""
    keys = [SKILL_KEYS.get(row["id"]) if row["known"] else None for row in rows]
    complete = len(keys) in (3, 4) and set(keys) == set("QWER"[:len(keys)])
    order, _ = priority_for(hero_id) if complete else ("", "")
    names = spell_names(hero_id)
    for row, key in zip(rows, keys):
        if not key:
            continue
        priority = order.index(key) + 1 if key in order else None
        row.update(skill_key=key, skill_name=names.get(key, ""), skill_priority=priority,
                   preferred=priority == 1, match="", tier=None, rank=None, rank_scope=None,
                   source="助手建议" if priority else "腾讯技能资料", stat_date=None,
                   message="" if priority else "R 不参与排序" if key == "R" else
                   "请选择英雄" if not hero_id else "暂无三键建议" if complete else "等待完整选项")
