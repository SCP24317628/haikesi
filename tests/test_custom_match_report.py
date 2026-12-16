"""Offline custom lobby summaries, with no account lookup or chat submission."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from haikesi.data import DataStore
from haikesi.draft_stats import Stats
from haikesi.game import DraftSeat
from haikesi.match_report import format_match_report
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("custom_report"), client=object())


def roster(size):
    return tuple(DraftSeat(i, hero, f"account-{i}", f"123456789{i}")
                 for i, hero in enumerate(("51", "164", "115", "21", "36", "8")[:size]))


def check_line(text, size, limit):
    prefix = f"海克斯匹配近{limit}场 胜率/KDA "
    assert text.startswith(prefix)
    assert len(text.splitlines()) == 1 and len(text.split("|")) == size
    assert len(text.encode("utf-16-le")) <= 240 and len(text.encode()) <= 235
    assert "account-" not in text and "123456789" not in text
    assert text.count("单人不分档") == int(size == 1)
    return [entry.strip() for entry in text.removeprefix(prefix).split("|")]


@pytest.mark.parametrize("size", range(1, 6))
@pytest.mark.parametrize("limit", (20, 50, 100))
def test_custom_all_missing_shows_actual_roster_only(store, size, limit):
    text = format_match_report(roster(size), [None] * size, store, limit, custom=True)
    expected = ["凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生"][:size]
    suffix = " 单人不分档" if size == 1 else ""
    assert check_line(text, size, limit) == [name + " 战绩暂缺" + suffix for name in expected]


def test_solo_valid_history_never_gets_a_title(store):
    text = format_match_report(roster(1), [Stats(4, 3, 2.35, 4100)], store, 50, custom=True)
    assert check_line(text, 1, 50) == ["凯特琳 4场75%/2.35 单人不分档"]


def test_only_valid_teammates_get_ranked(store):
    rows = [Stats(20, 12, 3.5, 2300), None, Stats(5, 4, 5.25, 3000), Stats(1, 2, 0)]
    text = format_match_report(roster(4), rows, store, 20, custom=True)
    assert check_line(text, 4, 20) == ["凯特琳 上等马 60%/3.50", "卡蜜尔 战绩暂缺",
                                       "吉格斯 千里马 5场80%/5.25", "厄运小姐 战绩暂缺"]
    rows[0] = Stats(20, 12, float("nan"))
    text = format_match_report(roster(4), rows, store, 20, custom=True)
    assert text.count("战绩暂缺") == 3 and "千里马" not in text


def test_largest_custom_report_keeps_all_five_and_the_mode(store):
    seats = tuple(DraftSeat(i, hero) for i, hero in enumerate(("9", "12", "18", "21", "23")))
    rows = [Stats(99, 99, 999)] * 5
    text = format_match_report(seats, rows, store, 100, custom=True)
    entries = check_line(text, 5, 100)
    for part, title in zip(entries, ("千里马", "上等马", "中等马", "下等马", "纯牛马")):
        assert title in part and "99场100%/999" in part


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
    assert text.startswith("海克斯近20场 胜率/KDA 凯特琳 50%/4.00") and text.count("暂无") == 4
