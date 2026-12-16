"""Offline checks for ordinary champion-select tips."""

import json
import re

import pytest

from haikesi.quickplay import _TIPS, quickplay
from haikesi.runtime import resources


def test_tips_match_bundled_roster_and_fit_preview():
    root = resources()
    heroes = json.loads((root / "tencent/heroes.json").read_bytes())["data"]
    spells = json.loads((root / "spell_names.json").read_bytes())
    assert _TIPS.keys() == heroes.keys() == spells.keys()
    seen = set()
    for hid, hero in heroes.items():
        combo, fight = quickplay(hid)
        assert set(combo).intersection(spells[hid]), hero["name"]
        for tip in (combo, fight):
            assert tip.isprintable() and 15 <= len(tip) <= 25, (hero["name"], tip)
            assert tip not in seen, (hero["name"], tip)
            assert "五杀" not in tip
            seen.add(tip)


def test_no_passive_only_slot_is_suggested_as_a_cast():
    for hid, slot in {"4": "E", "17": "E", "67": "W", "240": "W",
                      "254": "W", "523": "E"}.items():
        assert slot not in "".join(quickplay(hid)), hid
    assert "通碧" in quickplay("523")[0]


def test_form_changes_and_multi_key_spells():
    assert "豹形态" in quickplay("76")[0]
    assert "龙形态" in quickplay("102")[1]
    assert re.findall("[QWER]+", quickplay("910")[0]) == ["EE", "QE"]


@pytest.mark.parametrize("hid", ["", "0", "-1", "999999", "Annie"])
def test_unknown_hero_has_no_advice(hid):
    assert quickplay(hid) == ("", "")
