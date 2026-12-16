"""Deterministic one-message drafts and game advice using the packaged champion data."""
import pytest

from haikesi import coach
from haikesi.coach import format_coach, valid_coach_line, valid_coach_lines
from haikesi.data import DataStore
from haikesi.match_chat import team_commands
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def store():
    root = resources() / "tencent"
    return DataStore(root, root, client=object())


@pytest.mark.parametrize("team,bench,need,hero", [
    ("516 201 51 222 119", ["119", "115"], "补魔法伤害", "吉格斯"),
    ("516 201 115 99 101", ["119", "115"], "补物理伤害", "德莱文"),
    ("51 22 21 99 40", ["222", "54"], "补能开团的坦克", "墨菲特"),
    ("3 33 12 54 516", ["51"], "补远程持续输出", "凯特琳"),
    ("516 201 51 222 119", ["999999", "51"], "补魔法伤害", ""),
    ("51 22 21 99 40", [], "补能开团的坦克", ""),
])
def test_draft_suggestions_only_name_eligible_bench_heroes(store, team, bench, need, hero):
    body = format_coach(team.split(), store, draft=True, bench=bench)
    assert valid_coach_lines(body, draft=True) and not valid_coach_lines(body)
    assert need in body and body.isprintable() and body.count("。") == 3 and "对面突进多" not in body
    if hero:
        assert "备选可拿" + hero + "。" in body
    else:
        assert "备选可拿" not in body


@pytest.mark.parametrize("enemies,threat,action", [
    ("11 238 51 99 17", "对面突进多", "留控制"),
    ("16 36 22 51 17", "对面回复强", "集中爆发"),
    ("516 54 22 51 17", "对面前排多", "别越过前排"),
    ("115 101 22 51 17", "对面远程消耗强", "分散站"),
    ("11 238", "奥恩", "金克丝"),
    ("11 238 22 22 17", "奥恩", "金克丝"),
    ("11 238 51 99 999999", "奥恩", "金克丝"),
])
def test_game_advice_requires_complete_enemy_info_to_claim_a_threat(store, enemies, threat, action):
    body = format_coach("516 201 51 222 119".split(), store, enemies=enemies.split())
    assert valid_coach_lines(body) and not valid_coach_lines(body, draft=True)
    assert team_commands(body, coach=True) == ("/team " + body,)
    assert body.startswith("团战建议｜") and threat in body and action in body
    if threat == "奥恩":
        assert "对面" not in body and "突进多" not in body
        assert body == format_coach("516 201 51 222 119".split(), store)


def test_every_hero_can_receive_a_team_or_solo_hint(store):
    ids = sorted(store.heroes(), key=int)
    assert len(ids) >= 173
    for i, h in enumerate(ids):
        team = [ids[(i + k) % len(ids)] for k in range(5)]
        for draft in (True, False):
            text = format_coach(team, store, draft=draft, bench=[ids[(i+5) % len(ids)]])
            assert valid_coach_lines(text, draft=draft) and text.isprintable() and text.count("。") == 3
            assert all(word not in text for word in ("KDA", "综合分", "胜率", "楼", "/"))
            solo = format_coach([h], store, draft=draft)
            assert valid_coach_lines(solo, draft=draft) and "单人对局" in solo


@pytest.mark.parametrize("team", [[], ["51", ""], ["51", "51"], ["1", "2", "3", "4", "5", "6"], ["0"]])
def test_unknown_or_unselected_heroes_do_not_trigger_guesswork(store, team):
    with pytest.raises(ValueError):
        format_coach(team, store, draft=True)


def test_only_complete_phase_specific_hints_are_accepted(store):
    team = "516 201 51 222 119".split()
    draft = format_coach(team, store, draft=True, bench=["115"])
    fight = format_coach(team, store)
    for body, selecting in [(draft, True), (fight, False)]:
        assert valid_coach_lines(body, draft=selecting)
        assert valid_coach_line(body) == (not selecting)
        for changed in (body + " ", body.replace("。", "\n", 1), body[:-1], body.split("。")[0] + "。",
                        body + "\n" + body, body.replace("。", "\r\n", 1), body + "/all", body + "\ud800"):
            assert not valid_coach_lines(changed, draft=selecting)
            assert not valid_coach_line(changed)
            with pytest.raises(ValueError):
                team_commands(changed, coach=True)
    for changed in (draft.replace("吉格斯", "/all hello"), draft.replace("吉格斯", "假名字"),
                    draft.replace("吉格斯", "吉格斯\n"), draft.replace("优先", "自行输入"),
                    draft.replace("物理输出偏多", "对面突进多")):
        assert not valid_coach_lines(changed, draft=True)
    with pytest.raises(ValueError):
        team_commands(draft, coach=True)


def test_threat_and_follow_up_use_both_rosters_without_assuming_spell_state(store):
    team = "147 105 164 115 202".split()
    enemies = "895 897 68 112 17".split()
    body = format_coach(team, store, enemies=enemies)
    assert body == format_coach(team[::-1], store, enemies=enemies[::-1])
    assert all(word in body for word in ("吉格斯", "烬接W", "兰博", "维克托", "等关键控制", "卡蜜尔", "菲兹"))
    for altered in (enemies[:4], enemies[:-1] + ["112"], enemies[:-1] + ["99999"], []):
        neutral = format_coach(team, store, enemies=altered)
        assert "兰博" not in neutral and "维克托" not in neutral and "烬接W" in neutral
    swapped = format_coach(["147", "105", "164", "115", "222"], store, enemies=enemies)
    assert "烬" not in swapped and "吉格斯" in swapped
    assert "兰博" not in format_coach(team, store, draft=True, enemies=enemies)


@pytest.mark.parametrize("team,expected", [
    ("166 92 142 238 98", ("佐伊", "飞星", "劫", "慎", "嘲讽")),
    ("32 21 51 99 40", ("阿木木", "厄运小姐", "扫射")),
    ("54 157 40 99 51", ("墨菲特", "击飞", "亚索")),
    ("54 61 40 99 51", ("墨菲特", "奥莉安娜", "球")),
    ("22 51 40 99 105", ("艾希", "凯特琳", "夹子")),
    ("526 85 2 114 56", ("芮尔", "聚拢", "凯南", "先手")),
])
def test_teammates_get_specific_skill_sequences(store, team, expected):
    body = format_coach(team.split(), store)
    assert all(word in body for word in expected)
    assert team_commands(body, coach=True) == ("/team " + body,)


def test_against_divers_peel_takes_priority_over_telling_assassins_to_dive(store):
    team = "98 238 142 166 92".split()
    defense = format_coach(team, store, enemies="11 238 51 99 17".split())
    assert "突进多" in defense and "慎留嘲讽" in defense and "劫切后排" not in defense
    assert "劫切后排" in format_coach(team, store)


def test_longest_clause_combinations_fit_a_single_message_in_both_encodings():
    # Bound *all* combinations, including combinations no current lineup can trigger.
    def longest(phrases, encoding):
        return max(phrases, key=lambda text: len(text.encode(encoding)))
    for encoding in ("utf-8", "utf-16-le"):
        first = longest((*coach._OPEN.values(), *coach._SETUP.values(), *coach._kit(coach._LEAD).values()), encoding)
        second = longest(coach._THREAT.values(), encoding)
        last = longest((*coach._FINISH.values(), *coach._CLOSE.values(), *coach._PROTECT.values(),
                        *coach._kit(coach._PEEL).values(), *coach._kit(coach._FOLLOW).values()), encoding)
        body = coach._line(coach._FIGHT, (first, second, last))
        assert team_commands(body, coach=True) == ("/team " + body,)
        name = longest(coach._trusted_names().values(), encoding)
        hints = [(*coach._KEEP, first)]
        for problem, advice, job, fallback in coach._DRAFT.values():
            hints.extend([(problem, advice, fallback), (problem, advice + "，备选可拿" + name, job)])
        assert all(valid_coach_lines(coach._line(coach._BENCH, parts), draft=True) for parts in hints)
