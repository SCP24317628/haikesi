"""Offline custom lobby summaries, with no account lookup or chat submission."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from haikesi.data import DataStore
from haikesi.draft_stats import Stats
from haikesi.game import DraftSeat
from haikesi.match_report import format_match_report
from haikesi.runtime import resources

NAMES = ("凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生")


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("custom_report"), client=object())


def roster(size):
    return tuple(DraftSeat(i, hero, f"account-{i}", f"123456789{i}")
                 for i, hero in enumerate(("51", "164", "115", "21", "36", "8")[:size]))


def check_lines(text, size, names=NAMES):
    from haikesi.match_chat import team_commands

    entries = text.split("\n")
    assert len(entries) == size and "楼" not in text
    assert not any(token in text for token in ("综合分", "🦄", "🏇", "🐎", "🐴", "🐂"))
    for name, line in zip(names[:size], entries, strict=True):
        assert line.startswith(name + " ") and line.isprintable()
        assert len(line.encode("utf-16-le")) <= 240 and len(line.encode()) <= 235
    assert team_commands(text, custom=True, count=size) == tuple("/team " + line for line in entries)
    assert "account-" not in text and "123456789" not in text
    assert text.count("单人不分档") == int(size == 1)
    return entries


@pytest.mark.parametrize("size", range(1, 6))
@pytest.mark.parametrize("limit", (20, 50, 100))
def test_custom_all_missing_shows_actual_roster_only(store, size, limit):
    text = format_match_report(roster(size), [None] * size, store, limit, custom=True)
    expected = ["凯特琳 单人不分档 | 战绩暂缺"] if size == 1 else [f"{name} 战绩暂缺" for name in NAMES[:size]]
    assert check_lines(text, size) == expected


def test_solo_valid_history_never_gets_a_title(store):
    text = format_match_report(roster(1), [Stats(4, 3, 2.34, 3010)], store, 50, custom=True)
    assert check_lines(text, 1) == ["凯特琳 单人不分档 | 海斗胜率75% | KDA 2.3"]


def test_only_valid_teammates_get_ranked(store):
    rows = [Stats(20, 12, 3.5, 2300), None, Stats(5, 4, 5.28, 3000), Stats(1, 2, 0)]
    text = format_match_report(roster(4), rows, store, 20, custom=True)
    assert check_lines(text, 4) == ["凯特琳 上等马 | 海斗胜率60% | KDA 3.5",
                                    "卡蜜尔 战绩暂缺",
                                    "吉格斯 千里马 | 海斗胜率80% | KDA 5.3",
                                    "厄运小姐 战绩暂缺"]
    rows[0] = Stats(20, 12, float("nan"))
    text = format_match_report(roster(4), rows, store, 20, custom=True)
    assert text.count("战绩暂缺") == 3
    assert check_lines(text, 4)[2] == "吉格斯 未分档 | 海斗胜率80% | KDA 5.3"


def test_largest_custom_report_keeps_all_five_even_with_tied_scores(store):
    seats = tuple(DraftSeat(i, hero) for i, hero in enumerate(("9", "12", "18", "21", "23")))
    rows = [Stats(99, 99, 999, 2500)] * 5
    text = format_match_report(seats, rows, store, 100, custom=True)
    entries = check_lines(text, 5, ("费德提克", "阿利斯塔", "崔丝塔娜", "厄运小姐", "泰达米尔"))
    for part, title in zip(entries, ("千里马", "上等马", "中等马", "下等马", "纯牛马")):
        assert part.endswith(f" {title} | 海斗胜率100% | KDA 999.0")


@pytest.mark.parametrize("size,rows,limit", [(0, 0, 50), (6, 6, 50), (1, 2, 50), (4, 3, 50),
                                              (5, 5, 51), (5, 5, 50.0)])
def test_custom_rejects_invalid_dimensions(store, size, rows, limit):
    with pytest.raises(ValueError):
        format_match_report(roster(size), [None] * rows, store, limit, custom=True)


def test_does_not_weaken_seat_or_name_validation(store):
    seats = roster(2)
    with pytest.raises(ValueError):
        format_match_report([seats[0], replace(seats[1], cell=0)], [None, None], store, 50, custom=True)
    fake = Mock()
    fake.heroes.return_value = {"51": {"name": "/all"}}
    with pytest.raises(ValueError):
        format_match_report(roster(1), [None], fake, 50, custom=True)


def test_standard_criteria_are_unchanged_by_custom_support(store):
    with pytest.raises(ValueError):
        format_match_report(roster(1), [Stats(20, 10, 4)], store, 20)
    with pytest.raises(ValueError):
        format_match_report(roster(5), [None] * 5, store, 20)
    with pytest.raises(ValueError):
        format_match_report(roster(1), [None], store, 20, custom="false")
    text = format_match_report(roster(5), [Stats(20, 10, 4)] + [None] * 4, store, 20)
    assert text.splitlines()[0] == "凯特琳 未分档 | 海斗胜率50% | KDA 4.0"
    assert text.count("战绩暂缺") == 4
