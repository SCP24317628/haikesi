"""F6 text contract. Format both phases without posting or touching desktop input."""
import pytest

from haikesi.data import DataStore
from haikesi.draft_chat import chat_line
from haikesi.draft_stats import Stats
from haikesi.game import DraftSeat, GameState
from haikesi.match_chat import team_commands
from haikesi.match_report import format_match_report
from haikesi.report_lines import (DRAFT_CHAT_LIMIT, format_lines, format_match_lines, valid_line,
                                 valid_lines, valid_match_line, valid_match_lines)
from haikesi.runtime import resources


# Seat 3 has the best win rate, but seat 1 has the highest score.
ROWS = (
    Stats(50, 29, 5.1, 3320),
    Stats(50, 27, 4.1, 2680),
    Stats(50, 31, 3.8, 2950),
    Stats(50, 24, 3.5, 2230),
    Stats(50, 21, 1.1, 1850),
)
EXAMPLE = (
    "1楼 🦄 千里马 | 海斗胜率58% | KDA 5.1\n"
    "2楼 🐎 中等马 | 海斗胜率54% | KDA 4.1\n"
    "3楼 🏇 上等马 | 海斗胜率62% | KDA 3.8\n"
    "4楼 🐴 下等马 | 海斗胜率48% | KDA 3.5\n"
    "5楼 🐂 纯牛马 | 海斗胜率42% | KDA 1.1"
)
NAMES = ("凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生")
MATCH_EXAMPLE = (
    "凯特琳 千里马 | 海斗胜率58% | KDA 5.1\n"
    "卡蜜尔 中等马 | 海斗胜率54% | KDA 4.1\n"
    "吉格斯 上等马 | 海斗胜率62% | KDA 3.8\n"
    "厄运小姐 下等马 | 海斗胜率48% | KDA 3.5\n"
    "蒙多医生 纯牛马 | 海斗胜率42% | KDA 1.1"
)


def test_exact_five_seat_example_has_four_real_lf_and_no_trailing_line():
    text = format_lines(ROWS, 50)
    assert text == EXAMPLE
    assert text.count("\n") == 4 and not text.endswith("\n") and "\r" not in text
    assert valid_lines(text, 5) and not valid_line(text)
    assert all(valid_line(line) for line in text.split("\n"))


def test_both_keep_score_based_titles_only_draft_has_icons(tmp_path):
    seats = tuple(DraftSeat(i, hero) for i, hero in enumerate(("51", "164", "115", "21", "36")))
    state = GameState(connected=True, is_hex=True, phase="ChampSelect", queue_id=2400,
                      game_id="102", draft_room="test-room", draft_seats=seats)
    store = DataStore(resources() / "tencent", tmp_path, client=object())
    draft = chat_line(state, ROWS, store, 50)
    playing = format_match_report(seats, ROWS, store, 50)
    assert draft == EXAMPLE and playing == MATCH_EXAMPLE
    assert "楼" not in playing and playing.count("\n") == 4
    assert valid_match_lines(playing, 5) and not valid_lines(playing, 5)
    assert valid_lines(draft, 5) and not valid_match_lines(draft, 5)
    assert team_commands(playing) == tuple("/team " + line for line in MATCH_EXAMPLE.split("\n"))
    with pytest.raises(ValueError):
        team_commands(draft)
    for d, m in zip(draft.split("\n"), playing.split("\n"), strict=True):
        assert m.partition(" ")[2] == d.split(" ", 2)[2]
        assert valid_match_line(m) and not valid_line(m)
        assert valid_line(d) and not valid_match_line(d)


@pytest.mark.parametrize("score", ["3320", "暂无"])
def test_score_field_is_forbidden_in_both_phases(score):
    suffix = f" | 海斗综合分{score}"
    draft = EXAMPLE.replace("KDA 5.1", "KDA 5.1" + suffix)
    assert not valid_line(draft.split("\n", 1)[0])
    assert not valid_lines(draft, 5)
    legacy = MATCH_EXAMPLE.replace("KDA 5.1", "KDA 5.1" + suffix)
    assert not valid_match_line(legacy.split("\n", 1)[0])
    assert not valid_match_lines(legacy, 5)
    with pytest.raises(ValueError):
        team_commands(legacy)


def test_match_with_no_scores_shows_only_chinese_titles_and_ends_at_kda():
    rows = [Stats(20, wins, kda) for wins, kda in [(6, 3.8), (7, 2.9), (10, 3.1), (15, 4.3), (8, 3.3)]]
    text = format_match_lines(["阿克尚", "锐雯", "佐伊", "劫", "慎"], rows, 20)
    assert text.splitlines() == [
        "阿克尚 纯牛马 | 海斗胜率30% | KDA 3.8",
        "锐雯 下等马 | 海斗胜率35% | KDA 2.9",
        "佐伊 上等马 | 海斗胜率50% | KDA 3.1",
        "劫 千里马 | 海斗胜率75% | KDA 4.3",
        "慎 中等马 | 海斗胜率40% | KDA 3.3",
    ]
    assert len(team_commands(text)) == 5


def test_incomplete_scores_still_rank_by_win_rate_then_kda_in_both_phases():
    rows = [Stats(20, 10, 3.1, 4000), Stats(20, 10, 3.2), Stats(20, 12, 1.1, 1000)]
    assert format_lines(rows, 20) == (
        "1楼 🐎 中等马 | 海斗胜率50% | KDA 3.1\n"
        "2楼 🏇 上等马 | 海斗胜率50% | KDA 3.2\n"
        "3楼 🦄 千里马 | 海斗胜率60% | KDA 1.1")
    assert format_match_lines(NAMES[:3], rows, 20) == (
        "凯特琳 中等马 | 海斗胜率50% | KDA 3.1\n"
        "卡蜜尔 上等马 | 海斗胜率50% | KDA 3.2\n"
        "吉格斯 千里马 | 海斗胜率60% | KDA 1.1")


@pytest.mark.parametrize("rows,expected", [
    ([None], "1楼 单人不分档 | 战绩暂缺"),
    ([Stats(3, 2, 4.06)], "1楼 单人不分档 | 海斗胜率67% | KDA 4.1"),
    ([None, ROWS[0]], "1楼 战绩暂缺\n2楼 未分档 | 海斗胜率58% | KDA 5.1"),
    ([None] * 5, "1楼 战绩暂缺\n2楼 战绩暂缺\n3楼 战绩暂缺\n4楼 战绩暂缺\n5楼 战绩暂缺"),
])
def test_sparse_records_preserve_seats_and_never_assign_a_rank_to_one_player(rows, expected):
    assert format_lines(rows, 50) == expected
    assert valid_lines(expected, len(rows))
    assert all(valid_line(line) for line in expected.split("\n"))


@pytest.mark.parametrize("kda,shown", [(0, "0.0"), (-0.0, "0.0"), (999.9, "999.9"),
                                      (1000, "999+"), (20_000_000, "999+")])
def test_kda_boundaries_and_largest_report_round_trip(kda, shown):
    text = format_lines([Stats(100, 100, kda, 4000)] * 5, 100)
    assert all(line.endswith(f"海斗胜率100% | KDA {shown}") for line in text.split("\n"))
    assert len(text) <= DRAFT_CHAT_LIMIT and valid_lines(text, 5)
    playing = format_match_lines(NAMES, [Stats(100, 100, kda, 4000)] * 5, 100)
    assert valid_match_lines(playing, 5) and len(team_commands(playing)) == 5
    assert playing.count(f"海斗胜率100% | KDA {shown}") == 5


def test_invalid_records_are_unavailable_but_bad_score_preserves_valid_stats():
    rows = [Stats(0, 0, 1), Stats(50, 51, 2), Stats(51, 21, 2), Stats(2, 1, float("nan")),
            Stats(50, 0, 0, 4001)]
    text = format_lines(rows, 50)
    assert text == ("1楼 战绩暂缺\n2楼 战绩暂缺\n3楼 战绩暂缺\n4楼 战绩暂缺\n"
                    "5楼 未分档 | 海斗胜率0% | KDA 0.0")
    assert valid_lines(text, 5)
    assert format_match_lines(NAMES, rows, 50).endswith(
        "蒙多医生 未分档 | 海斗胜率0% | KDA 0.0")


def test_control_characters_are_not_part_of_a_seat_or_command():
    for char in map(chr, [*range(32), 127, 133, 0x200B, 0x2028, 0x2029, 0x202E, 0xFEFF]):
        lines = EXAMPLE.split("\n")
        lines[1] = lines[1].replace("4.1", char + "4.1")
        assert not valid_line(lines[1]), repr(char)
        assert not valid_lines("\n".join(lines), 5), repr(char)
        match_lines = MATCH_EXAMPLE.split("\n")
        match_lines[1] = match_lines[1].replace("4.1", char + "4.1")
        assert not valid_match_line(match_lines[1]), repr(char)
        assert not valid_match_lines("\n".join(match_lines), 5), repr(char)


@pytest.mark.parametrize("invalid", [
    "/all 1楼 战绩暂缺", "1楼 战绩暂缺\n/team 2楼 战绩暂缺", "1楼 战绩暂缺 /all test",
    "0楼 战绩暂缺", "6楼 战绩暂缺", "１楼 战绩暂缺", "2楼 单人不分档 | 战绩暂缺",
    "1楼 🦄 千里马 | 海斗胜率101% | KDA 5.1",
    "1楼 🦄 千里马 | 海斗胜率58% | KDA -1.1",
    "1楼 🦄 千里马 | 海斗胜率58% | KDA 5.1 | ",
])
def test_single_line_rejects_commands_invalid_seats_and_out_of_range_values(invalid):
    assert not valid_line(invalid)
    changed = invalid + "\n" + EXAMPLE.split("\n", 1)[1]
    assert not valid_lines(changed, 5)


@pytest.mark.parametrize("changed", [
    EXAMPLE + "\n", "\n" + EXAMPLE, EXAMPLE.replace("\n", "\n\n", 1),
    EXAMPLE.replace("\n", "\r\n"), EXAMPLE.replace("\n", r"\n"), EXAMPLE.replace("\n", " "),
    EXAMPLE.replace("2楼", "1楼"), EXAMPLE.rsplit("\n", 1)[0], "\n".join(reversed(EXAMPLE.split("\n"))),
    EXAMPLE.replace("🦄 千里马", "单人不分档"), EXAMPLE + "\n/all test",
])
def test_draft_rejects_malformed_team(changed):
    assert not valid_lines(changed, 5)


@pytest.mark.parametrize("name", [
    "1楼", "1楼 凯特琳", "凯特琳 1楼", "凯特琳 /all", "/team 凯特琳", "凯特琳\n/team 卡蜜尔",
    "凯特琳  ", "凯特琳\u200b", "未知英雄", "女警", "Caitlyn", "烈娜塔·戈拉斯克", "卡 密 尔",
])
def test_match_only_accepts_exact_bundled_names(name):
    changed = MATCH_EXAMPLE.replace("凯特琳", name)
    assert not valid_match_line(changed.split("\n", 1)[0])
    assert not valid_match_lines(changed, 5)
    with pytest.raises(ValueError):
        format_match_lines((name, *NAMES[1:]), ROWS, 50)
    with pytest.raises(ValueError):
        team_commands(changed)


@pytest.mark.parametrize("changed", [
    MATCH_EXAMPLE.replace("凯特琳", "吉格斯"), MATCH_EXAMPLE.replace("卡蜜尔", "2楼"),
    MATCH_EXAMPLE.replace("千里马", "单人不分档"), MATCH_EXAMPLE.replace("58%", "101%"),
    MATCH_EXAMPLE.replace("千里马", "🦄 千里马"), MATCH_EXAMPLE.replace("纯牛马", "□□ 纯牛马"),
    MATCH_EXAMPLE.replace("KDA 5.1", "KDA -1.1"),
    MATCH_EXAMPLE.replace("\n", "\r\n"), MATCH_EXAMPLE + "\n", MATCH_EXAMPLE.rsplit("\n", 1)[0],
    MATCH_EXAMPLE + "\n/all test", MATCH_EXAMPLE.replace(" | ", " /team "),
])
def test_match_rejects_duplicates_mixed_phases_and_invalid_lines(changed):
    assert not valid_match_lines(changed, 5)
    with pytest.raises(ValueError):
        team_commands(changed)


@pytest.mark.parametrize("count", [0, 4, 6, 5.0, "5", True, None])
def test_declared_seat_count_must_match_exactly(count):
    assert not valid_lines(EXAMPLE, count)
    assert not valid_match_lines(MATCH_EXAMPLE, count)
