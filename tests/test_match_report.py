"""Offline single-message report formatting. No live players or chat."""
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
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("match_report"), client=object())


def seats(ids=("51", "164", "115", "21", "36")):
    return tuple(DraftSeat(i, key, f"test-account-{i}", f"123456789{i}") for i, key in enumerate(ids))


def check_line(text):
    assert len(text.encode("utf-16-le")) // 2 <= 120 and len(text.encode()) <= 235
    assert len(text.splitlines()) == 1 and len(text.split("|")) == 5
    assert text.startswith("海克斯近") and "胜率/KDA" in text
    assert "test-account-" not in text and "123456789" not in text and "/all" not in text


@pytest.mark.parametrize("limit", (20, 50, 100))
def test_line_uses_seat_order_but_validated_score_for_titles(store, limit):
    rows = [Stats(limit, limit // 2, 5.36, score) for score in (4300, 1000, 2500, 1700, 3000)]
    report = format_match_report(seats(), rows, store, limit)
    check_line(report)
    assert f"近{limit}场" in report
    for item, hero, title in zip(report.split("|"), ("凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生"),
                                 ("千里马", "纯牛马", "中等马", "下等马", "上等马")):
        assert hero in item and title in item and "50%/5.36" in item


def test_missing_history_stays_unranked_and_partial_counts_are_visible(store):
    rows = [None, Stats(3, 2, 3.68), Stats(0, 0, 0), Stats(11, 0, 0), Stats(1, 1, float("nan"))]
    report = format_match_report(seats(), rows, store, 50)
    check_line(report)
    assert report.count("暂无") == 3
    assert "卡蜜尔 千里马 3场66.7%/3.68" in report
    assert "厄运小姐 上等马 11场0%/0.00" in report
    assert "中等马" not in report and "nan" not in report
    rows[3] = None
    assert "千里马" not in format_match_report(seats(), rows, store, 50)


def test_long_hero_names_and_extreme_values_keep_every_entry(store):
    rows = [Stats(99, 99, kda) for kda in (99.99, 100.55, 998.99, 999, 2000)]
    report = format_match_report(seats(("888", "136", "20", "8", "69")), rows, store, 100)
    check_line(report)
    for hero in ("烈娜塔", "龙王", "努努", "吸血鬼", "蛇女"):
        assert hero in report
    assert "999+" in report and report.count("99场100%") == 5
    rows = [Stats(99, 99, 999)] * 5
    report = format_match_report(seats(("9", "12", "18", "21", "23")), rows, store, 100)
    check_line(report)
    assert report.endswith("纯牛马99场100%/999.0")


def test_all_bundled_champion_names_fit_and_stay_distinct(store):
    heroes = list(store.heroes())
    known = set()
    for start in range(0, len(heroes), 5):
        ids = heroes[start:start+5]
        line = format_match_report(seats((ids+heroes)[:5]), [Stats(50, 25, 2)] * 5, store, 50)
        check_line(line)
        entries = line.removeprefix("海克斯近50场 胜率/KDA ").split("|")
        known.update(entry.strip().split()[0] for entry in entries[:len(ids)])
    assert len(known) == len(heroes)


@pytest.mark.parametrize("name", [None, "", "/all", "a\nb", "a\rb", "a|b", "a\tb", "a\u2028b", "x" * 80])
def test_unsafe_champion_text_rejected(name):
    fake = Mock()
    fake.heroes.return_value = {s.hero: {"name": name} for s in seats()}
    with pytest.raises(ValueError):
        format_match_report(seats(), [Stats(50, 4, 5)] * 5, fake, 50)


def test_invalid_or_empty_report_rejected(store):
    rows = [Stats(50, 20, 3)] * 5
    team = seats()
    for roster, records, limit in ((team[:4], rows, 50), (team, rows[:4], 50), (team, rows, 25),
                                   (team, [None]*5, 50), (team, [Stats(4, 5, 2)]*5, 50),
                                   (team[:-1]+(replace(team[-1], cell=0),), rows, 50)):
        with pytest.raises(ValueError):
            format_match_report(roster, records, store, limit)
