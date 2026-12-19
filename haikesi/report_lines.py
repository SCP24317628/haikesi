"""Report formats use seat numbers in champion select and trusted champion names in game."""
from __future__ import annotations

from dataclasses import replace
from functools import cache
from math import isfinite
import re

from .data import DataStore
from .draft_stats import Stats, _TITLES, labels
from .runtime import resources


DRAFT_CHAT_LIMIT = 220
_CHAMPION = re.compile(r"[\u4e00-\u9fff]+(?: ?· ?[\u4e00-\u9fff]+)?")
_STATS = re.compile(r"海斗胜率(?:100|[1-9]?[0-9])% \| KDA (?:[0-9]{1,3}\.[0-9]|999\+)")
# The in-game chat font renders each emoji as two missing glyphs.
_MATCH_TITLES = {title: title.rsplit(" ", 1)[-1] for title in _TITLES}


@cache
def _trusted_names():
    """Use the verified, packaged Tencent dictionary, never player names or free text."""
    root = resources() / "tencent"
    heroes = DataStore(root, root, client=object()).heroes()
    return {hid: row["name"] for hid, row in heroes.items()
            if isinstance(row, dict) and row.get("id") == hid
            and isinstance(row.get("name"), str) and _CHAMPION.fullmatch(row["name"])}


def champion_name(hero_id: str) -> str:
    return _trusted_names().get(hero_id, "")


def _stats_text(row: Stats) -> str:
    kda = f"{row.kda:z.1f}" if row.kda <= 999.9 else "999+"
    return f"海斗胜率{row.wins / row.games:.0%} | KDA {kda}"


def opponent_lines(hero_ids, rows, limit):
    """Use the same relative ranks as the allied report, ordered by title."""
    rows = clean_rows(rows, limit)
    names = [champion_name(h) for h in hero_ids]
    if (not 1 <= len(names) <= 5 or len(rows) != len(names) or not all(rows)
            or not all(names) or len(set(names)) != len(names)):
        raise ValueError("对方英雄或战绩不完整")
    titles = labels(rows)
    # A one-player custom opponent roster has no peer to compare against, but
    # F7 still needs a deterministic, valid /all line.  Treat that sole
    # visible opponent as the top entry for the purpose of the public report.
    if len(rows) == 1 and rows[0] is not None:
        titles = [_TITLES[0]]
    ranked = {icon: f"{name} | {_stats_text(row)}"
              for icon, name, row in zip(titles, names, rows, strict=True)}
    return "\n".join(f"{title} {ranked[icon]}"
                     for icon, title in list(_MATCH_TITLES.items())[:len(names)])


def valid_opponent_line(line):
    if not isinstance(line, str) or len(line) > 64:
        return False
    grade, _, rest = line.partition(" ")
    return grade in _MATCH_TITLES.values() and bool(_match_opponent_name(rest))


def _match_opponent_name(value):
    name, _, stats = value.partition(" | ")
    return name if name in _trusted_names().values() and _STATS.fullmatch(stats) else ""


def valid_opponent_lines(text, hero_ids):
    """Only accept the expected ranks and each of the verified enemy champions once."""
    if (not isinstance(text, str) or not 1 <= len(hero_ids) <= 5
            or len(text) > 65 * len(hero_ids)):
        return False
    names = {champion_name(h) for h in hero_ids}
    lines = text.split("\n")
    if "" in names or len(names) != len(hero_ids) or len(lines) != len(hero_ids):
        return False
    for title, line in zip(_MATCH_TITLES.values(), lines):
        grade, _, rest = line.partition(" ")
        name = _match_opponent_name(rest)
        if grade != title or name not in names:
            return False
        names.remove(name)
    return not names


def clean_rows(rows, limit) -> list[Stats | None]:
    """Missing scores do not invalidate real win and KDA records."""
    if type(limit) is not int or limit not in (20, 50, 100) or not 1 <= len(rows) <= 5:
        raise ValueError("简报人数或统计范围异常")
    cleaned = []
    for row in rows:
        if not (isinstance(row, Stats) and type(row.games) is int and 0 < row.games <= limit
                and type(row.wins) is int and 0 <= row.wins <= row.games
                and type(row.kda) in (int, float) and row.kda >= 0
                and (type(row.kda) is int or isfinite(row.kda))):
            cleaned.append(None)
        elif row.score is not None and not (type(row.score) is int and 1000 <= row.score <= 4000):
            cleaned.append(replace(row, score=None))
        else:
            cleaned.append(row)
    return cleaned


def _format(prefixes, rows, *, in_game):
    solo = len(rows) == 1
    lines = []
    for prefix, row, title in zip(prefixes, rows, labels(rows), strict=True):
        if row is None:
            lines.append(f"{prefix} " + ("单人不分档 | " if solo else "") + "战绩暂缺")
            continue
        if in_game and title:
            title = _MATCH_TITLES[title]
        grade = "单人不分档" if solo else title or "未分档"
        lines.append(f"{prefix} {grade} | {_stats_text(row)}")
    return "\n".join(lines)


def format_lines(rows, limit) -> str:
    rows = clean_rows(rows, limit)
    return _format((f"{n}楼" for n in range(1, len(rows) + 1)), rows, in_game=False)


def format_match_lines(names, rows, limit, *, require_history=False) -> str:
    rows = clean_rows(rows, limit)
    if require_history and not any(rows):
        raise ValueError("全队近期战绩暂缺")
    if len(names) != len(rows) or not all(isinstance(name, str) for name in names):
        raise ValueError("局内英雄资料暂缺")
    text = _format(names, rows, in_game=True)
    if not valid_match_lines(text, len(rows)):
        raise ValueError("局内英雄或战绩格式异常")
    return text


def _valid_body(body, titles):
    if body == "战绩暂缺":
        return True
    grade, sep, stats = body.partition(" | ")
    if not sep or grade not in (*titles, "单人不分档", "未分档"):
        return False
    return (grade == "单人不分档" and stats == "战绩暂缺") or bool(_STATS.fullmatch(stats))


def valid_line(line: str) -> bool:
    """Accept only a single generated seat line, never commands or control characters."""
    return (isinstance(line, str) and 3 < len(line) <= 64 and line[0] in "12345"
            and line[1:3] == "楼 " and (line[0] == "1" or "单人不分档" not in line)
            and _valid_body(line[3:], _TITLES))


def valid_lines(text: str, count: int) -> bool:
    """LF separates seats. No heading, extra blank line, repeated or omitted seat."""
    if type(count) is not int or not 1 <= count <= 5 or not isinstance(text, str) or len(text) > DRAFT_CHAT_LIMIT:
        return False
    lines = text.split("\n")
    if len(lines) != count:
        return False
    for n, line in enumerate(lines, 1):
        if (not line.startswith(f"{n}楼 ") or not valid_line(line)
                or ("单人不分档" in line) != (count == 1)):
            return False
    return True


def _match_name(line):
    if not isinstance(line, str) or not 3 < len(line) <= 64:
        return ""
    # Tencent retains spaces around the middle dot in 烈娜塔 · 戈拉斯克.
    match = _CHAMPION.match(line)
    if not match or match[0] not in _trusted_names().values():
        return ""
    rest = line[match.end():]
    return match[0] if rest.startswith(" ") and _valid_body(rest[1:], _MATCH_TITLES.values()) else ""


def valid_match_line(line: str) -> bool:
    """Only one champion and its statistics, without a chat command or seat number."""
    return bool(_match_name(line))


def valid_match_lines(text: str, count: int) -> bool:
    """Every in-game line is sent separately. Require exactly one per distinct champion."""
    if type(count) is not int or not 1 <= count <= 5 or not isinstance(text, str) or len(text) > 65 * count:
        return False
    lines = text.split("\n")
    if len(lines) != count:
        return False
    seen = set()
    for line in lines:
        name = _match_name(line)
        if not name or name in seen or ("单人不分档" in line) != (count == 1):
            return False
        seen.add(name)
    return True
