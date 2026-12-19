"""Offline acceptance matrix for the 4.3.6 player release.

This module deliberately uses synthetic GameState/Live Client observations. It
checks the complete message and recommendation contract for ordinary Mayhem
matchmaking and confirmed custom rooms, without claiming that a real game was
opened or that a real player's history was queried.
"""

from dataclasses import replace

import pytest

from haikesi import aramhex
from haikesi.coach import format_coach, valid_coach_lines
from haikesi.data import DataStore
from haikesi.draft_chat import chat_line, format_report, ready as draft_ready
from haikesi.draft_stats import Stats
from haikesi.game import DraftSeat, GameState
from haikesi.match_chat import team_commands
from haikesi.match_chat import prepare_opponents
from haikesi.match_report import format_match_report
from haikesi.recommendation import recommend
from haikesi.report_lines import (
    opponent_lines,
    valid_lines,
    valid_match_lines,
    valid_opponent_lines,
)
from haikesi.runtime import resources


HERO_IDS = ("51", "164", "115", "21", "36")
HERO_NAMES = ("凯特琳", "卡蜜尔", "吉格斯", "厄运小姐", "蒙多医生")
TITLES = ("千里马", "上等马", "中等马", "下等马", "纯牛马")


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    root = resources() / "tencent"
    return DataStore(root, tmp_path_factory.mktemp("full-acceptance"), client=object())


def seats(size):
    return tuple(DraftSeat(i + 1, hero, f"accept-user-{i}", str(900 + i))
                 for i, hero in enumerate(HERO_IDS[:size]))


def rows(size):
    # Descending scores make the expected rank order deterministic while still
    # exercising the score fallback and the no-score path in separate tests.
    return [Stats(50, 50 - i * 5, 5.0 - i * .4, 3300 - i * 400)
            for i in range(size)]


def state(size, *, custom, in_game):
    roster = seats(size)
    return GameState(
        connected=True,
        phase="InProgress" if in_game else "ChampSelect",
        hero_id=HERO_IDS[0],
        team_ids=[s.hero for s in roster],
        game_id="accept-game",
        queue_id=3270 if custom else 2400,
        is_hex=True,
        in_game=in_game,
        draft_room="accept-room" if not in_game else "",
        draft_seats=roster if not in_game else (),
        match_seats=roster if in_game else (),
        custom_game=custom,
        opponent_seats=tuple(DraftSeat(10 + i, hero, f"enemy-{i}", str(990 + i))
                             for i, hero in enumerate(("164", "555", "83", "122", "72")[:size]))
        if in_game else (),
    )


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("size", range(1, 6))
def test_champ_select_f6_and_f8_matrix(store, custom, size):
    """F6 and F8 are valid for every supported custom size and a 5-player match."""
    if not custom and size != 5:
        pytest.skip("普通海克斯匹配由客户端确认固定五人队伍")
    current = state(size, custom=custom, in_game=False)
    assert draft_ready(current)

    report = format_report(current, rows(size), store, 50)
    body = chat_line(current, rows(size), store, 50)
    assert valid_lines(body, size)
    assert len(body.splitlines()) == size
    assert "海斗综合分" not in report + body
    assert all(f"{HERO_NAMES[i]} 个人" in report for i in range(size))
    if size == 1:
        assert "单人不分档" in body
    else:
        assert all(title in body for title in TITLES[:size])
    draft_coach = format_coach([seat.hero for seat in current.draft_seats], store,
                               draft=True, bench=("115",))
    assert valid_coach_lines(draft_coach, draft=True)


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("size", range(1, 6))
def test_in_game_f6_f7_f8_matrix(store, custom, size):
    """In-game reports use champion names, independent /all lines, and one coach line."""
    if not custom and size != 5:
        pytest.skip("普通海克斯匹配由客户端确认固定五人队伍")
    current = state(size, custom=custom, in_game=True)
    assert len(current.match_seats) == size

    report = format_match_report(current.match_seats, rows(size), store, 50,
                                 custom=custom)
    assert valid_match_lines(report, size)
    assert len(report.splitlines()) == size
    assert "海斗综合分" not in report
    assert all(HERO_NAMES[i] in report for i in range(size))
    if size == 1:
        assert "单人不分档" in report
    else:
        assert all(title in report for title in TITLES[:size])
    assert team_commands(report, custom=custom, count=size) == tuple(
        "/team " + line for line in report.splitlines())

    enemy_text = opponent_lines([seat.hero for seat in current.opponent_seats],
                                rows(size), 50)
    assert valid_opponent_lines(enemy_text, [seat.hero for seat in current.opponent_seats])
    assert len(enemy_text.splitlines()) == size
    assert all(line.startswith("/all ") for line in
               ("/all " + line for line in enemy_text.splitlines()))
    # One opponent is still published as the top public rank. This is separate
    # from the allied single-player "单人不分档" wording.
    assert "千里马" in enemy_text
    assert "海斗综合分" not in enemy_text

    coach = format_coach([seat.hero for seat in current.match_seats], store,
                         enemies=[seat.hero for seat in current.opponent_seats])
    assert valid_coach_lines(coach)
    assert team_commands(coach, custom=custom, count=size, coach=True) == (
        "/team " + coach,)


@pytest.mark.parametrize("custom", [False, True])
@pytest.mark.parametrize("size", range(1, 6))
def test_f7_preparation_matrix_uses_verified_opponents(store, custom, size, monkeypatch):
    """The real F7 preparation path works for each supported roster size."""
    if not custom and size != 5:
        pytest.skip("普通海克斯匹配由客户端确认固定五人队伍")
    current = state(size, custom=custom, in_game=True)
    current = replace(current, game_id="123456")
    enemy_ids = [seat.hero for seat in current.opponent_seats]
    monkeypatch.setattr(
        "haikesi.match_chat.LiveReader.read",
        lambda self, hero: {"allies": [seat.hero for seat in current.match_seats
                                         if seat.hero != hero],
                            "enemies": enemy_ids},
    )
    monkeypatch.setattr(
        "haikesi.match_chat._one_history",
        lambda client, seat, queue_id, limit, active, **kwargs: Stats(
            limit, limit - seat.cell % 5, 4.0 - seat.cell / 10),
    )
    result = prepare_opponents(current, store, 50, object(), lambda: True)
    assert result.status == ""
    assert result.valid_count == size
    assert valid_opponent_lines(result.text, enemy_ids)
    assert len(result.text.splitlines()) == size
    assert "千里马" in result.text


def test_all_hero_offer_matrix_and_entire_catalog(store):
    """Every bundled hero and every bundled card can pass the pure renderer."""
    catalog = list(store.augments())
    assert len(store.heroes()) == 173 and len(catalog) >= 200
    for hero_id in store.heroes():
        rows_for_hero = recommend(store, hero_id, catalog, pure_mode=True)
        assert len(rows_for_hero) == len(catalog)
        assert all(row["id"] in store.augments() and row["hero_name"] for row in rows_for_hero)
        assert not any(row["preferred"] or row.get("match") for row in rows_for_hero)


def test_special_openings_every_hero_pentakill_and_destiny(store):
    """Five-kill Q/W/E and Destiny samples remain hero-scoped for all heroes."""
    for hero_id in store.heroes():
        skills = recommend(store, hero_id, ["3170", "3171", "3172"], pure_mode=True)
        assert [row.get("skill_key") for row in skills] == ["Q", "W", "E"]
        assert all(row["hero_name"] == store.heroes()[hero_id]["name"] for row in skills)
        for item in aramhex.destiny_items(hero_id):
            assert item["item"] in store.items()
            assert item["games"] > 0 and 0 <= item["wins"] <= item["games"]


def test_special_gold_snapshot_is_explicit_and_does_not_fabricate_event_data(store):
    """The gold opener path uses only explicit Live Client fields."""
    from haikesi.live import parse_live

    data = {
        "activePlayer": {
            "riotId": "local#accept", "currentGold": 1300,
            "selectedAugmentIds": ["1029", "3081"],
        },
        "allPlayers": [{
            "riotId": "local#accept", "team": "ORDER", "championId": 51,
            "items": [],
        }],
        "gameData": {"gameTime": 1},
        "events": {"Events": [{"EventName": "untrusted-season-hint", "augmentId": 999999}]},
    }
    parsed = parse_live(data, "51", store)
    assert parsed["augments"] == ["1029", "3081"]
    assert parsed["gold"] == 1300.0
    assert "999999" not in parsed["augments"]


def test_special_shop_and_build_data_are_available_for_all_heroes(store):
    """Regular builds and Destiny first-item rows are safe for every hero."""
    from haikesi.builds import build_configs
    from haikesi.shop_overlay import shop_guide

    for hero_id, hero in store.heroes().items():
        detail = store.hero_detail(hero_id)
        configs = build_configs(hero, detail)
        assert configs and len(configs) <= 3
        guide = shop_guide(store, hero_id)
        assert guide is not None and guide.hero.id == hero_id
        for item in aramhex.destiny_items(hero_id):
            assert item["item"] in store.items()

