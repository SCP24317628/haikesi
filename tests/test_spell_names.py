"""Offline tests for the Tencent spell importer and packaged recommendations."""
from __future__ import annotations

import json

import pytest

from haikesi.data import DataError, DataStore
from haikesi.main import _snapshot_check
from haikesi.runtime import resources
from scripts import update_spell_names as importer


ANNIE = {"id": "1", "alias": "Annie"}
SPELLS = {"Q": "碎裂之火", "W": "焚烧", "E": "熔岩护盾", "R": "提伯斯之怒"}


def page(hero=ANNIE, names=SPELLS):
    return {"hero": {"heroId": hero["id"], "alias": hero["alias"]},
            "spells": [{"heroId": hero["id"], "spellKey": k.lower(), "name": name}
                       for k, name in reversed(names.items())]}


def test_spell_key_not_position_handles_passive_duplicates_and_transformations():
    data = page()
    data["spells"].extend([dict(data["spells"][0]), {"heroId": "1", "spellKey": "passive", "name": "嗜火"}])
    assert importer.spell_names(data, ANNIE) == SPELLS
    data["spells"][0]["name"] = "亢奋 /  痛殴"
    data["spells"][4]["name"] = "亢奋 / 痛殴"
    assert importer.spell_names(data, ANNIE)["R"] == "亢奋 / 痛殴"


@pytest.mark.parametrize("hero, key, old, current", [
    ({"id": "102", "alias": "Shyvana"}, "Q", "龙牙突刺", "焚焰打击"),
    ({"id": "102", "alias": "Shyvana"}, "W", "烈火燎原", "烈火圣盾"),
    ({"id": "102", "alias": "Shyvana"}, "E", "烈焰吐息", "爆炎吐息"),
    ({"id": "800", "alias": "Mel"}, "Q", "耀光齐射", "耀光弹幕"),
])
def test_only_reviewed_reworks_resolve_conflicting_rows(hero, key, old, current):
    data = page(hero, {**SPELLS, key: old})
    with pytest.raises(ValueError):
        importer.spell_names(data, hero)
    data["spells"].append({"heroId": hero["id"], "spellKey": key, "name": current})
    for _ in range(2):
        assert importer.spell_names(data, hero)[key] == current
        data["spells"].reverse()
    data["spells"].append({"heroId": hero["id"], "spellKey": key, "name": "另一个技能"})
    with pytest.raises(ValueError):
        importer.spell_names(data, hero)


@pytest.mark.parametrize("name", ["", None, "  ", "Missing_Name", "未知技能", "火焰\n技能",
                                  "熔岩护盾", "火焰�", "<b>火焰</b>", "火" * 41])
def test_bad_or_repeated_name_is_rejected(name):
    with pytest.raises(ValueError):
        importer.spell_names(page(names={**SPELLS, "Q": name}), ANNIE)


@pytest.mark.parametrize("field, value", [("heroId", "2"), ("alias", "Mel")])
def test_reject_wrong_hero(field, value):
    data = page()
    data["hero"][field] = value
    with pytest.raises(ValueError):
        importer.spell_names(data, ANNIE)


@pytest.mark.parametrize("changes", [{"heroId": "2"}, {"spellKey": "passive"},
                                    {"spellKey": "Q"}, {"spellKey": "QE"}])
def test_reject_foreign_missing_conflicting_or_unknown_slot(changes):
    data = page()
    data["spells"][0].update(changes)
    with pytest.raises(ValueError):
        importer.spell_names(data, ANNIE)


@pytest.mark.parametrize("network_error", [False, True])
def test_build_failure_never_replaces_previous_lookup(monkeypatch, network_error):
    def fake_fetch(self, url, cancel):
        if network_error:
            raise DataError("模拟断网")
        return {"hero": {}, "spells": []}

    monkeypatch.setattr(importer.TencentClient, "json", fake_fetch)
    monkeypatch.setattr(importer, "atomic_json", lambda *_: pytest.fail("Incomplete export written"))
    assert importer.main() == 1


def test_all_bundled_skill_offers_offline():
    root = resources()
    # An inert client and the bundle as the only data source keep this test offline.
    store = DataStore(root / "tencent", root / "tencent", client=object())
    report = _snapshot_check(store, root)["pentakill"]
    assert report == {"heroes": 173, "spell_names": 692, "priorities": 172,
                      "names_only": ["523"], "offers_checked": 346}
    assert json.loads((root / "spell_names.json").read_bytes())["1"] == SPELLS


@pytest.mark.parametrize("error", ["extra_preferred", "wrong_rank", "wrong_key", "wrong_name"])
def test_offline_check_detects_bad_offer(monkeypatch, error):
    root = resources()
    store = DataStore(root / "tencent", root / "tencent", client=object())
    recommend = store.recommend

    def broken(hero_id, ids):
        rows = recommend(hero_id, ids)
        if error == "extra_preferred":
            for row in rows:
                row["preferred"] = True
        elif error == "wrong_rank":
            rows[0]["skill_priority"] = 99
        elif error == "wrong_key":
            rows[0]["skill_key"] = "R"
        else:
            rows[0]["skill_name"] = "未知技能"
        return rows

    monkeypatch.setattr(store, "recommend", broken)
    with pytest.raises(ValueError, match="五杀乐队"):
        _snapshot_check(store, root)
