"""Coverage for the local Tencent dictionary and supplemental player terms."""
import pytest

from haikesi.data import DataStore
from haikesi.hero_aliases import HERO_ALIASES
from haikesi.hero_search import HeroSearch
from haikesi.runtime import resources


@pytest.fixture(scope="module")
def heroes(tmp_path_factory):
    return DataStore(resources() / "tencent", tmp_path_factory.mktemp("hero-cache")).heroes()


def test_roster_and_player_terms(heroes):
    search = HeroSearch(heroes)
    assert HERO_ALIASES.keys() <= heroes.keys()
    for hid, hero in heroes.items():
        for query in (hero["name"], hero["nick"], hero["alias"], *HERO_ALIASES.get(hid, ())):
            result = search.find(query)
            assert result and result[0] == hid, (query, hid, result)
            assert result.count(hid) == 1


@pytest.mark.parametrize("hid,queries", [
    ("51", ("女警", "皮城女警", "凯特林", "Ｃａｉｔｌｙｎ", "nü jing", "nvjing", "NJ", "pcnj")),
    ("164", ("卡密尔", "卡蜜尔", "卡米尔", "青钢影", "青刚影", "剪刀腿", "camille", "QGY", " qing gang ying ")),
    ("64", ("盲僧", "瞎子", "Lee Sin")),
    ("21", ("女枪", "赏金", "MF")),
    ("81", ("EZ", "探险家")),
    ("157", ("快乐风男", "疾风剑豪", "yasuo")),
    ("39", ("刀妹", "刀锋意志")),
    ("86", ("德玛", "草丛伦")),
])
def test_common_names(heroes, hid, queries):
    search = HeroSearch(heroes)
    for query in queries:
        assert search.find(query)[0] == hid, query


def test_ambiguous_and_missing_terms(heroes):
    search = HeroSearch(heroes, order=lambda hid: hid != "887")
    assert search.find("刀妹")[:2] == ["39", "887"]
    assert search.find("ez") == ["81"]
    assert search.find(" ") == search.ids
    assert search.find("不存在的英雄") == search.find("· *") == []
    assert "51" in search.find("城女")


def test_new_dictionary_and_offline_fallbacks():
    heroes = {"51": {"name": "凯特琳"}, "164": {"name": "卡蜜尔"},
              "9999": {"name": "新英雄", "nick": "新称号", "alias": "NewHero", "keywords": "新外号,NEW"}}
    search = HeroSearch(heroes)
    for query in ("新外号", "新称号", "new", "new hero"):
        assert search.find(query) == ["9999"]
    assert search.find("女警") == ["51"]
    assert search.find("卡密尔") == search.find("青钢影") == ["164"]
    assert not search.find("外号new")
