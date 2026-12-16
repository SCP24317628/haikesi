"""Offline in-game report formatting. No live players or chat."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from haikesi.data import DataStore
from haikesi.draft_stats import Stats, summarize
from haikesi.game import DraftSeat
from haikesi.match_report import format_match_report
from haikesi.report_lines import valid_match_lines
from haikesi.runtime import resources

NAMES = ("凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生")


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("match_report"), client=object())


def seats(ids=("51", "164", "115", "21", "36")):
    return tuple(DraftSeat(i, key, f"test-account-{i}", f"123456789{i}") for i, key in enumerate(ids))


def check_lines(text, names=NAMES):
    lines = text.split("\n")
    assert len(lines) == 5 and valid_match_lines(text, 5)
    assert not any(token in text for token in ("楼", "综合分", "🦄", "🏇", "🐎", "🐴", "🐂"))
    for name, line in zip(names, lines, strict=True):
        assert line.startswith(name + " ") and line.isprintable()
        assert len(line.encode("utf-16-le")) <= 240 and len(line.encode()) <= 235
    assert "test-account-" not in text and "123456789" not in text and "/" not in text
    assert "海克斯近" not in text and "场" not in text and "101胜率" not in text
    return lines


@pytest.mark.parametrize("limit", (20, 50, 100))
def test_lines_use_seat_order_but_validated_scores_for_titles(store, limit):
    from haikesi.match_chat import team_commands

    scores = (3320, 1300, 2500, 1700, 3000)
    rows = [Stats(limit, limit // 2, 5.36, score) for score in scores]
    report = format_match_report(seats(), rows, store, limit)
    lines = check_lines(report)
    titles = ("千里马", "纯牛马", "中等马", "下等马", "上等马")
    assert lines == [f"{name} {title} | 海斗胜率50% | KDA 5.4"
                     for name, title in zip(NAMES, titles, strict=True)]
    assert team_commands(report) == tuple("/team " + line for line in lines)


def test_in_game_example_and_old_payloads_rejected(store):
    from haikesi.match_chat import team_commands

    team = seats(("166", "164", "115", "21", "36"))
    rows = [Stats(20, 6, 3.8, 1000)] + [Stats(20, 4, 1, 2500)] * 4
    text = format_match_report(team, rows, store, 20)
    assert team_commands(text)[0] == "/team 阿克尚 纯牛马 | 海斗胜率30% | KDA 3.8"
    for old in (text.replace("纯牛马", "🐂 纯牛马"), text.replace("KDA 3.8", "KDA 3.8 | 海斗综合分1000")):
        assert not valid_match_lines(old, 5)
        with pytest.raises(ValueError):
            team_commands(old)


def test_missing_history_keeps_champion_and_rates_use_actual_counts(store):
    rows = [None, Stats(3, 2, 3.68), Stats(0, 0, 0), Stats(11, 0, 0), Stats(1, 1, float("nan"))]
    report = format_match_report(seats(), rows, store, 50)
    lines = check_lines(report)
    for i in (1, 3, 5):
        assert lines[i-1] == f"{NAMES[i-1]} 战绩暂缺"
    assert lines[1] == "卡蜜尔 千里马 | 海斗胜率67% | KDA 3.7"
    assert lines[3] == "厄运小姐 上等马 | 海斗胜率0% | KDA 0.0"
    assert "中等马" not in report and "nan" not in report
    rows[3] = None
    assert check_lines(format_match_report(seats(), rows, store, 50))[1] == "卡蜜尔 未分档 | 海斗胜率67% | KDA 3.7"


def test_history_summary_score_is_optional_and_kda_uses_cumulative_counts(store):
    cases = []
    for i, (kills, assists, deaths) in enumerate(((4, 6, 0), (3, 5, 4)), 1):
        player = dict(puuid="test-account-0", championId=51, kills=kills, assists=assists,
                      deaths=deaths, win=i == 1)
        cases.append(dict(gameId=i, queueId=2400, gameMode="KIWI", gameDuration=900, participants=[player]))
    row = summarize(cases, puuid="test-account-0", summoner_id="", queue_id=2400)
    assert row.games == 2 and row.kda == 4.5 and row.score is None
    report = format_match_report(seats(), [row] + [None] * 4, store, 50)
    assert check_lines(report)[0] == "凯特琳 未分档 | 海斗胜率50% | KDA 4.5"


def test_invalid_score_preserves_stats_and_falls_back_to_win_rate_then_kda(store):
    scores = (1000, 4000, 999, 4001, True)
    rows = [Stats(50, wins, kda, score) for wins, kda, score in
            zip((29, 29, 20, 40, 10), (5.1, 3.2, 5, 2, 6), scores, strict=True)]
    lines = check_lines(format_match_report(seats(), rows, store, 50))
    assert lines == ["凯特琳 上等马 | 海斗胜率58% | KDA 5.1",
                     "卡蜜尔 中等马 | 海斗胜率58% | KDA 3.2",
                     "吉格斯 下等马 | 海斗胜率40% | KDA 5.0",
                     "厄运小姐 千里马 | 海斗胜率80% | KDA 2.0",
                     "蒙多医生 纯牛马 | 海斗胜率20% | KDA 6.0"]


def test_long_hero_names_and_extreme_values_keep_every_entry(store):
    from haikesi.match_chat import team_commands

    rows = [Stats(99, 99, kda) for kda in (99.99, 100.55, 998.99, 999, 2000)]
    report = format_match_report(seats(("888", "136", "20", "8", "69")), rows, store, 100)
    lines = check_lines(report, ("烈娜塔 · 戈拉斯克", "奥瑞利安·索尔", "努努和威朗普", "弗拉基米尔", "卡西奥佩娅"))
    assert team_commands(report) == tuple("/team " + line for line in lines)
    assert report.count("海斗胜率100%") == 5 and lines[-1].endswith("KDA 999+")


def test_all_bundled_champions_use_their_full_names_without_floors(store):
    from haikesi.match_chat import team_commands

    dictionary = store.heroes()
    heroes = list(dictionary)
    rows = [Stats(50, 25, 2, 2500)] * 5
    # Sliding a five-player window by one puts every champion in every seat.
    for start in range(len(heroes)):
        roster = seats((heroes + heroes[:4])[start:start+5])
        text = format_match_report(roster, rows, store, 50)
        lines = check_lines(text, [dictionary[s.hero]["name"] for s in roster])
        assert team_commands(text) == tuple("/team " + line for line in lines)


def test_duplicate_champion_or_different_real_name_for_same_id_rejected(store):
    rows = [Stats(50, 20, 3)] * 5
    with pytest.raises(ValueError, match="英雄"):
        format_match_report(seats(("51", "164", "51", "21", "36")), rows, store, 50)
    fake = Mock()
    fake.heroes.return_value = store.heroes()
    fake.heroes.return_value["51"]["name"] = "奥恩"
    with pytest.raises(ValueError, match="英雄"):
        format_match_report(seats(), rows, fake, 50)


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
    with pytest.raises(ValueError, match="英雄"):
        format_match_report(team[:4] + (replace(team[-1], hero="999999"),), rows[:4] + [None], store, 50)
