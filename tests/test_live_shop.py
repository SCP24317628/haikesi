"""Offline fixtures only. Never request an actual player's Live Client state."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest
import requests

from haikesi import live
from haikesi.data import DataStore
from haikesi.shop_advice import ShopAdvisor, purchase_steps
from haikesi.shop_overlay import shop_guide


def store():
    root = Path(__file__).resolve().parents[1] / "resources" / "tencent"
    return DataStore(root, root)


def test_both_live_keys_and_chinese_titles_resolve_the_entire_catalog():
    heroes = store().heroes()
    for hid, hero in heroes.items():
        alias = hero["alias"]
        for key in (f"game_character_displayname_{alias}", f"Character_{alias}_Name"):
            assert live.live_champion({"rawChampionName": key}, heroes, require_raw=True) == hid
        assert live.live_champion({"championName": hero["nick"]}, heroes) == hid


def test_live_keys_reject_ambiguous_unknown_or_conflicting_identifiers():
    heroes = store().heroes()
    row = {"rawChampionName": "Character_Seraphine_Name", "championName": "星籁歌姬"}
    assert live.live_champion(dict(row, championId=164), heroes) is None
    for raw in ("Character_Unknown_Name", "Character_Seraphine_Name_tail", "Character__Name"):
        assert live.live_champion(dict(row, rawChampionName=raw), heroes) is None
    ambiguous = dict(heroes, extra=heroes["147"])
    assert live.live_champion(row, ambiguous) is None
    assert live.live_champion({"championName": "星籁歌姬"}, ambiguous) is None


@pytest.fixture
def snapshot():
    return {"activePlayer": {"riotId": "local#123", "summonerName": "local", "currentGold": 875.5},
            "allPlayers": [
                {"riotId": "local#123", "summonerName": "local", "rawChampionName": "game_character_displayname_Caitlyn",
                 "team": "ORDER", "items": [{"itemID": 1038}, {"itemID": 1042}, {"itemID": 1042}]},
                {"riotId": "other#456", "team": "CHAOS", "rawChampionName": "game_character_displayname_Swain"},
                {"riotId": "ally#789", "team": "ORDER", "rawChampionName": "game_character_displayname_Annie"}],
            "events": {"Events": [{"EventName": "GameEnd", "Result": "Win"}]}}


def test_single_local_request_contains_no_player_identity(snapshot):
    session = MagicMock()
    session.__enter__.return_value = session
    response = session.get.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_content.return_value = [json.dumps(snapshot).encode()]
    reader = live.LiveReader(store())
    with patch.object(live.requests, "Session", return_value=session):
        assert reader.read("51") == {"gold": 875.5, "items": ["1038", "1042", "1042"],
                                     "enemies": ["50"], "allies": ["1"], "result": "win", "augments": []}
        assert session.trust_env is False
        session.get.assert_called_once_with("https://127.0.0.1:2999/liveclientdata/allgamedata",
            verify=False, timeout=(.25, .5), allow_redirects=False, stream=True)
        assert set(vars(reader)) == {"store"}
        response.status_code = 302
        assert reader.read("51") == live._empty()
        response.status_code = 200
        for chunks in ([b"broken"], [b"x" * (live._LIMIT + 1)]):
            response.iter_content.return_value = chunks
            assert reader.read("51") == live._empty()
        session.get.side_effect = requests.Timeout("unavailable")
        assert reader.read("51") == live._empty()


def test_reject_ambiguous_or_stale_player(snapshot):
    data = store()
    snapshot["gameData"] = {"gameTime": 100}
    snapshot["activePlayer"]["level"] = 8
    snapshot["allPlayers"][1]["items"] = [{"itemID": 3084}]
    assert live.parse_live(snapshot, "50", data) == live._empty()
    snapshot["allPlayers"].append(dict(snapshot["allPlayers"][0]))
    assert live.parse_live(snapshot, "51", data) == live._empty()
    snapshot["allPlayers"].pop()
    snapshot["activePlayer"]["riotId"] = "absent#42"
    assert live.parse_live(snapshot, "51", data) == live._empty()
    snapshot["activePlayer"].pop("riotId")
    assert live.parse_live(snapshot, "51", data)["gold"] == 875.5
    snapshot["allPlayers"][0]["championId"] = 50
    assert live.parse_live(snapshot, "51", data) == live._empty()


def test_visible_gear_stays_with_recognized_champion_in_team_order(snapshot):
    active = snapshot["activePlayer"]
    active["level"] = 18
    snapshot["gameData"] = {"gameTime": 630.95, "playerName": "private"}
    local, enemy, ally = snapshot["allPlayers"]
    local.update(team="CHAOS", level=17)
    enemy["team"] = "ORDER"
    ally.update(team="CHAOS", items=[{"itemID": 1058}, {"itemID": 1058, "count": 5}])
    snapshot["allPlayers"] = [
        enemy,
        {"team": "ORDER", "championId": 999999, "items": [{"itemID": 1001}]},
        ally,
        {"team": "CHAOS", "championId": 22, "items": [{"itemID": 999999}]},
        local,
        {"team": "ORDER", "championName": "Ashe", "riotId": "private#123",
         "items": [None, {"itemID": "3031", "displayName": "private"}, {"itemID": True},
                   {"itemID": 999999}, {"itemID": 1042}]},
        {"team": "ORDER", "championId": 12, "items": [{"itemID": 1001}] * 17},
        {"team": "NEUTRAL", "championId": 4, "items": [{"itemID": 3084}]},
    ]
    assert live.parse_live(snapshot, "51", store()) == {
        "gold": 875.5, "items": ["1038", "1042", "1042"], "level": 18, "game_time": 630,
        "allies": ["1", "22"], "ally_items": [["1058", "1058"], []],
        "enemies": ["50", "22", "12"], "enemy_items": [[], ["3031", "1042"], []],
        "unresolved_opponents": True,  # Unknown champion 999999 must block a public ranking.
        "augments": [], "result": "win",
    }


def test_known_context_survives_missing_local_inventory(snapshot):
    local, enemy, ally = snapshot["allPlayers"]
    local.pop("items")
    local["level"] = 1
    snapshot["activePlayer"]["level"] = False
    snapshot["gameData"] = {"gameTime": 0.0}
    enemy["items"] = [{"itemID": "3084"}]
    ally["items"] = [{"itemID": 999999}]
    parsed = live.parse_live(snapshot, "51", store())
    assert parsed["gold"] is None and not parsed["items"]
    assert parsed["level"] == 1 and type(parsed["level"]) is int
    assert parsed["game_time"] == 0 and type(parsed["game_time"]) is int
    assert parsed["enemy_items"] == [["3084"]]
    assert parsed["allies"] == ["1"] and "ally_items" not in parsed


@pytest.mark.parametrize("level, seconds", [
    (True, False), (0, -0.01), (22, "55"), (5.5, float("inf")), ("8", float("nan")), (None, None),
])
def test_invalid_or_missing_context_is_not_inferred(snapshot, level, seconds):
    snapshot["activePlayer"]["level"] = level
    snapshot["gameData"] = {"gameTime": seconds}
    snapshot["allPlayers"][1].update(level=18, items=[{"itemID": 999999}])
    snapshot["allPlayers"].pop()
    parsed = live.parse_live(snapshot, "51", store())
    assert parsed == {"gold": 875.5, "items": ["1038", "1042", "1042"],
                      "enemies": ["50"], "allies": [], "result": "win", "augments": []}


@pytest.mark.parametrize("value", [True, None, -1, "1000", float("inf"), float("nan")])
def test_untrusted_gold_does_not_hide_end_event(snapshot, value):
    snapshot["activePlayer"]["currentGold"] = value
    snapshot["events"]["Events"][0]["Result"] = "Lose"
    parsed = live.parse_live(snapshot, "51", store())
    assert parsed["gold"] is None and parsed["result"] == "loss"


def test_only_explicit_selected_augment_ids_and_game_end(snapshot):
    data = store()
    active = snapshot["activePlayer"]
    active["augments"] = [1361, 1319]
    snapshot["events"]["Events"] = [{"EventName": "ChampionKill", "Result": "Win"}]
    parsed = live.parse_live(snapshot, "51", data)
    assert parsed["augments"] == [] and not parsed["result"]
    active["selectedAugments"] = [{"augmentID": 1361}]
    assert live.parse_live(snapshot, "51", data)["augments"] == ["1361"]
    snapshot["allPlayers"][0]["selectedAugmentIds"] = [1319]
    assert live.parse_live(snapshot, "51", data)["augments"] == []
    for val in (["missing"], [1361, 1361], [999999], [{"id": 1361}]):
        active["selectedAugments"] = val
        assert not live.parse_live(snapshot, "51", data)["augments"]


@pytest.fixture(scope="module")
def advisor():
    data = store()
    return ShopAdvisor(data, "51", shop_guide(data, "51"))


def test_recipe_handles_exact_cost_duplicates_and_cycles(advisor):
    def steps(iid, owned):
        return purchase_steps(iid, advisor.items, advisor.recipes, owned)
    assert steps("3031", ["1038", "1018", "1037"])[-1].cost == 725
    assert steps("3006", ["1001", "1042"])[-1].cost == 550
    assert steps("3006", ["1001", "1042", "1042"])[-1].cost == 300
    assert steps("3089", ["1058"])[-1].cost == 2300
    assert steps("3089", ["1058", "1058"])[-1].cost == 1100
    assert steps("3084", ["1011", "1028"])[-1].cost == 1700
    assert not purchase_steps("1011", advisor.items, {"1011": ["1011"]}, [])
    assert not steps("missing", [])


def test_partial_purchase_and_full_inventory(advisor):
    assert advisor.advise(live._empty(), []) is None
    row = advisor.advise({"items": ["1038"], "gold": 875.5}, ["1336"])
    assert (row.buy, row.target, row.cost, row.gold) == ("1037", "3031", 875, 875)
    slots = ["1038", "1018", "1037", "1042", "1042", "1001", "2052"]
    row = advisor.advise({"items": slots, "gold": 724.99}, ["1336"])
    assert not row.buy and row.missing == 1
    row = advisor.advise({"items": slots, "gold": 725}, ["1336"])
    assert row.buy == "3031" and row.cost == 725
    row = advisor.advise({"items": ["1042"] * 6, "gold": 5000}, ["1336"])
    assert not row.buy and "已满" in row.counter


def test_tasks_are_not_interchangeable(advisor):
    state = {"items": ["3068"], "gold": 2800}
    result = advisor.advise(state, ["1361"])
    assert result.buy == "6664" and "1/2" in result.note
    assert advisor.advise(state, ["1319"]).buy != "6664"
    assert advisor.advise({"items": ["223069"]}, ["1361"]).target not in ("3068", "6664")
    assert advisor.advise({"items": ["3157"]}, ["1156"]).target == "3089"
    assert advisor.advise({"items": ["3074", "3748"]}, ["2141"]).target == "6698"
    assert advisor.advise({}, ["1152"]).target == "3084"
    assert advisor.advise({}, ["1336"]).cost is None


def test_mitigation_and_owned_conflict(advisor):
    assert "回复" in advisor.advise({"enemies": ["16"]}, []).counter
    assert not advisor.advise({"enemies": ["16"], "items": ["3123"]}, []).counter
    assert "法伤" in advisor.advise({"enemies": ["1", "7", "9"]}, []).counter
    assert "物伤" in advisor.advise({"enemies": ["22", "51", "222"]}, []).counter
    result = advisor.advise({"items": ["3033", "3031"], "gold": 3500}, [])
    assert result.target != "3036" and "跳过" in result.counter


def test_dynamic_overlay_offscreen():
    subprocess.run([sys.executable, "-B", "-m", "tests.test_live_shop"],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=30,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1"))


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt
    from haikesi.shop_overlay import ShopOverlay
    from haikesi.vision import window as win
    block = _block_network()
    app = _qt()
    data = store()
    widget = ShopOverlay()
    rect = win.Rect(0, 0, 1920, 1080)
    widget.set_context({"items": ["3068"], "gold": 2800, "enemies": ["16"]}, ["1361"])
    widget.present(data, "50", rect)
    app.processEvents()
    assert widget.isVisible() and widget._advice.buy == "6664"
    picture = widget.grab().toImage()
    widget.set_context({"items": ["3084"], "gold": 400}, [])
    app.processEvents()
    assert "3084" in widget._advice.owned and picture != widget.grab().toImage()
    widget.set_context({}, [])
    assert widget._advice is None
    widget.hide()
    assert not block["attempts"]


@pytest.mark.parametrize("dead,deaths,valid", [(True, 2, True), (False, 0, True),
                                                ("no", True, False), (1, -1, False)])
def test_round_data_only_uses_confirmed_local_player(snapshot, dead, deaths, valid):
    snapshot["allPlayers"][0].update(isDead=dead, scores={"deaths": deaths})
    snapshot["allPlayers"][1].update(isDead=True, scores={"deaths": 9})
    parsed = live.parse_live(snapshot, "51", store())
    if valid:
        assert parsed["is_dead"] is dead and parsed["deaths"] == deaths
    else:
        assert "is_dead" not in parsed and "deaths" not in parsed
    other = live.parse_live(snapshot, "50", store())
    assert "is_dead" not in other and "deaths" not in other
