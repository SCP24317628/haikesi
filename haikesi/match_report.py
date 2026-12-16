"""Build a seat-ordered in-game report from verified teammates' histories."""
from __future__ import annotations

from .report_lines import champion_name, format_match_lines


def _champion(heroes, hero_id):
    entry = heroes.get(hero_id)
    name = champion_name(hero_id)
    if not name or not isinstance(entry, dict):
        raise ValueError("局内英雄资料暂缺")
    if entry.get("name") != name:
        raise ValueError("局内英雄名称异常")
    return name


def format_match_report(seats, rows, store, limit, *, custom=False) -> str:
    """Bind each history to the verified champion in the current team order."""
    count = len(seats)
    if (type(custom) is not bool or not 1 <= count <= 5 or (not custom and count != 5)
            or len(rows) != count or type(limit) is not int or limit not in (20, 50, 100)
            or len({seat.cell for seat in seats}) != count):
        raise ValueError("本局队伍或统计范围不完整")
    heroes = store.heroes()
    names = [_champion(heroes, seat.hero) for seat in seats]
    return format_match_lines(names, rows, limit, require_history=not custom)
