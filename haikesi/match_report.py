"""Build one game-chat message from the current team's verified history."""
from __future__ import annotations

from math import isfinite
import re

from .draft_stats import Stats, labels


# Only the five longest champion names in the bundled dictionary need aliases.
_SHORT_NAMES = {
    "烈娜塔·戈拉斯克": "烈娜塔", "奥瑞利安·索尔": "龙王", "努努和威朗普": "努努",
    "弗拉基米尔": "吸血鬼", "卡西奥佩娅": "蛇女",
}


def _champion(entry):
    name = entry.get("name") if isinstance(entry, dict) else None
    if not isinstance(name, str):
        raise ValueError("局内英雄资料暂缺")
    name = _SHORT_NAMES.get(name.replace(" ", ""), name)
    if not re.fullmatch(r"[\u4e00-\u9fffA-Za-z]{1,4}", name):
        raise ValueError("局内英雄名称异常")
    return name


def _valid(row, limit):
    return (isinstance(row, Stats) and type(row.games) is int and 0 < row.games <= limit
            and type(row.wins) is int and 0 <= row.wins <= row.games
            and type(row.kda) in (int, float) and isfinite(row.kda) and row.kda >= 0
            and (row.score is None or type(row.score) is int))


def format_match_report(seats, rows, store, limit, *, custom=False) -> str:
    """Keep the roster in seat order, with the same titles as champion select."""
    count = len(seats)
    if (type(custom) is not bool or not 1 <= count <= 5 or (not custom and count != 5)
            or len(rows) != count or type(limit) is not int or limit not in (20, 50, 100)
            or len({seat.cell for seat in seats}) != count):
        raise ValueError("本局队伍或统计范围不完整")
    rows = [row if _valid(row, limit) else None for row in rows]
    if not custom and not any(rows):
        raise ValueError("全队近期战绩暂缺")
    heroes = store.heroes()
    names = [_champion(heroes.get(seat.hero)) for seat in seats]
    titles = [label.rsplit(" ", 1)[-1] for label in labels(rows)]
    mode = "海克斯匹配" if custom else "海克斯"
    header = f"{mode}近{limit}场 胜率/KDA"
    missing = "战绩暂缺" if custom else "暂无"
    # Prefer readable spacing and precise ratios. If the sample sizes differ,
    # keep the actual counts even when the line needs a more compact layout.
    formats = ((" ", " | ", 1, 2), (" ", "|", 0, 2), ("", "|", 0, 1))
    if custom:
        # Keep the longer mode label even with five long names and three-digit KDAs.
        formats += (("", "|", 0, 0),)
    for gap, divider, rate_dp, kda_dp in formats:
        parts = []
        for name, title, row in zip(names, titles, rows):
            if not row:
                parts.append(name + gap + missing)
                continue
            sample = f"{row.games}场" if row.games < limit else ""
            rate = f"{row.wins / row.games:.{rate_dp}%}".replace(".0%", "%")
            kda = f"{row.kda:.{kda_dp}f}" if row.kda <= 999 else "999+"
            parts.append(gap.join(filter(None, (name, title, f"{sample}{rate}/{kda}"))))
        text = header + " " + divider.join(parts)
        if count == 1:
            text += " 单人不分档"
        if len(text.encode("utf-16-le")) <= 240 and len(text.encode("utf-8")) <= 235:
            return text
    raise ValueError("本局战绩简报过长")
