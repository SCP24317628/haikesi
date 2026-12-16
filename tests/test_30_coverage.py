"""3.0 release coverage. Use synthetic observations, never a game client or desktop.

Run with python -B -m pytest -s tests/test_30_coverage.py to print denominators.
The thirteen opening examples use Tencent 26.21–26.24 notes and the 16.24
zh_CN kiwi_goh_*_title and _long_desc strings. Events below are test
inputs, not a claim that the live API exposes a season-star identifier.
"""
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


def _store(cache):
    from haikesi.data import DataStore
    from haikesi.runtime import resources

    return DataStore(resources() / "tencent", cache, client=object())


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    """Read each validated public resource once for the exhaustive inner loops."""
    from haikesi.runtime import resources

    store = _store(tmp_path_factory.mktemp("coverage-30"))
    heroes, catalog, ranks = store.heroes(), store.augments(), store.hero_rank()
    details = {hid: store.hero_detail(hid) for hid in heroes}
    assert heroes.keys() == ranks.keys() and len(heroes) == 173
    assert {store.metadata("hero_" + hid)["stat_date"] for hid in heroes} == {"2026-12-14"}
    assert all(len(d["augments"]) == len({r["id"] for r in d["augments"]}) for d in details.values())
    raw = json.loads((resources() / "aramhex" / "snapshot.json").read_bytes())
    assert raw["stats"].keys() == heroes.keys()
    assert (raw["meta"]["seq"], raw["meta"]["patch"], raw["meta"]["stat_date"]) == (27, "16.24", "2026-12-13")
    return SimpleNamespace(
        heroes=lambda: heroes, augments=lambda: catalog, hero_rank=lambda: ranks,
        hero_detail=details.__getitem__, metadata=store.metadata, raw=raw,
        augment_rank=Mock(side_effect=AssertionError("Unexpected global ranking lookup")),
    )


def test_all_champions_cross_entire_catalog(bundle):
    from haikesi.app import pick_text
    from haikesi.pentakill import SKILL_KEYS
    from haikesi.recommendation import recommend

    totals, missing, conflicts = Counter(), Counter(), Counter()
    catalog = bundle.augments()
    for hid, hero in bundle.heroes().items():
        official = {r["id"]: r for r in bundle.hero_detail(hid)["augments"]}
        samples = bundle.raw["stats"][hid]
        assert set(official) | set(samples) <= catalog.keys()
        rows = recommend(bundle, hid, list(catalog), pure_mode=True)
        assert [row["id"] for row in rows] == list(catalog)
        for row in rows:
            aid = row["id"]
            assert row["known"] and row["hero_name"] == hero["name"]
            assert not row["preferred"] and not row["match"]
            assert row["global_win_rate"] is row["overall_win"] is None
            if aid in official:
                ref = official[aid]
                assert (row["rank"], row["tier"], row["pick"]) == (
                    ref["overall_rank"], ref["overall_tier"], ref["pick"])
                assert row["rank_scope"] == "hero_overall" and row["source"] == "腾讯101"
                assert pick_text(row)[0] == ref["overall_tier"]
                if ref["rarity"] != catalog[aid]["rarity"]:
                    conflicts[aid, ref["rarity"], catalog[aid]["rarity"]] += 1
            else:
                assert row["rank"] is row["tier"] is row["pick"] is None
            measured = row.get("holder_stats")
            if aid in samples:
                n, wins = samples[aid][:2]
                assert (measured["games"], measured["wins"], measured["losses"]) == (n, wins, n - wins)
                assert measured["win_rate"] == wins / n and measured["low_sample"] == (n < 3000)
                assert row["holder_source"] == "AramHex" and row["holder_patch"] == "16.24"
                if aid not in SKILL_KEYS:
                    assert ("小样本" in row["reason"]) == (n < 3000)
                    assert ("%" in row["reason"]) == (n >= 3000)
                totals["both_small" if n < 3000 else "both_large"] += int(aid in official)
                totals["samples_only"] += int(aid not in official)
            else:
                assert measured is None and "%" not in "".join(pick_text(row))
                if aid in official:
                    missing[aid] += 1
                    assert "暂无" in row["reason"]
                else:
                    totals["neither"] += 1
    print("Full catalog", len(bundle.heroes()) * len(catalog), dict(totals), "no sample", dict(missing),
          "rarity conflict", dict(conflicts))
    assert totals == {"both_large": 19023, "both_small": 3893, "samples_only": 1680, "neither": 17270}
    assert missing == {"1337": 173}
    assert conflicts == {("2010", "gold", "prismatic"): 51}


def test_disputed_rarity_cannot_supply_a_forecast(bundle):
    from haikesi.tab_data import quality_of, offer_quality

    assert quality_of(bundle, "2010") is None
    for others in (["1029", "3086"], ["1030", "1058"]):
        assert offer_quality(bundle, ["2010", *others]) is None


def test_all_picks_have_honest_synergy_scope(bundle):
    from haikesi.tab_data import _LINKS, quality_of, synergies

    scope, anchors, pairs = Counter(), set(), set()
    regular = {aid for aid in bundle.augments() if quality_of(bundle, aid)}
    for hid, ranking in bundle.hero_rank().items():
        best = ranking["top_augments"][:3]
        pool = {r["id"] for r in bundle.hero_detail(hid)["augments"]}
        usable = pool & regular
        assert len(set(best)) == 3 and set(best) <= pool
        assert synergies(bundle, hid, [])[0][0] in best
        for picked in pool:
            rows = synergies(bundle, hid, [picked])
            if picked in usable and usable.intersection(_LINKS.get(picked, {})):
                assert rows and rows[0][0] == picked, (hid, picked)
            if not rows:
                scope["empty"] += 1
                continue
            assert 1 <= len(rows) <= 3 and len({r[1] for r in rows}) == len(rows)
            anchor = rows[0][0]
            if anchor == picked:
                scope["direct"] += 1
                anchors.add(anchor)
            else:
                assert anchor in best
                scope["top_three_fallback"] += 1
            for a, b, reason, label in rows:
                assert a == anchor and b in pool and a != b and reason
                assert "2010" not in (a, b)
                if hid == "145" and {a, b} == {"1029", "3086"}:
                    assert "61.9%" in label
                else:
                    assert label == "效果推断"
                pairs.add(tuple(sorted((a, b))))
    print("Tencent ranked synergies", dict(scope), "direct anchors", len(anchors),
          "distinct pairs returned", len(pairs))
    assert sum(scope.values()) == 23089


def test_both_directions_of_missing_data_for_every_hero(bundle, monkeypatch):
    from haikesi import aramhex
    from haikesi.recommendation import recommend, top_augments
    from haikesi.tab_data import synergies

    empty_detail = SimpleNamespace(**{**vars(bundle), "hero_detail": lambda hid: {}})
    no_board = SimpleNamespace(**{**vars(bundle), "hero_rank": lambda: {}})
    for hid, rank in bundle.hero_rank().items():
        ids = list(bundle.raw["stats"][hid])
        rows = recommend(empty_detail, hid, ids, pure_mode=True)
        assert all(not r["rank"] and not r["tier"] and r.get("holder_stats") for r in rows)
        assert not synergies(empty_detail, hid, ["1029"])
        assert top_augments(no_board, hid, bundle.hero_detail(hid)) == rank["top_augments"][:3]
        assert top_augments(no_board, hid, {}) == []
    monkeypatch.setattr(aramhex, "_snapshot", lambda: {})
    for hid in bundle.heroes():
        ranked = {r["id"]: r["overall_rank"] for r in bundle.hero_detail(hid)["augments"]}
        rows = recommend(bundle, hid, [*ranked, "3170", "3171", "3172", "3173"], pure_mode=True)
        assert not aramhex.destiny_items(hid)
        for row in rows:
            assert row["rank"] == ranked.get(row["id"])
            assert row.get("holder_stats") is None
            assert "暂无" in (row["message"] if row.get("skill_key") else row["reason"])


def test_dictionary_gap_preserves_skill_keys_but_never_guesses_the_hero(bundle):
    from haikesi.app import pick_text
    from haikesi.recommendation import recommend
    from haikesi.tab_data import synergies

    no_titles = SimpleNamespace(**{**vars(bundle), "augments": lambda: {}})
    ids = ["3170", "3171", "3172", "3173", "1029", "3081"]
    for hid in bundle.heroes():
        rows = recommend(no_titles, hid, ids, pure_mode=True)
        assert [pick_text(r)[0] for r in rows[:4]] == list("QWER")
        assert all(not r["known"] and not r["rank"] and not r.get("holder_stats") for r in rows[4:])
        assert not synergies(no_titles, hid, ["1029"])
    for hid in (None, "999999"):
        rows = recommend(bundle, hid, ids, pure_mode=True)
        assert all(not r["rank"] and not r.get("holder_stats") and "%" not in "".join(pick_text(r))
                   for r in rows)


def test_all_card_titles_pentakill_keys_and_destiny_choices(bundle):
    from haikesi import aramhex
    from haikesi.app import pick_text
    from haikesi.pentakill import SKILL_KEYS, spell_names
    from haikesi.recommendation import recommend
    from haikesi.vision.skill_titles import OfferMatcher

    # 3176 is a generic event marker. It is not a fifth spell.
    names = {aid: r["name"] for aid, r in bundle.augments().items() if aid != "3176"}
    missing, builds, count = set(), Counter(), Counter()
    for hid in bundle.heroes():
        matcher = OfferMatcher(names, hid)
        assert all(matcher.exact(name) == aid for aid, name in names.items()), hid
        spells = spell_names(hid)
        assert set(spells) == set("QWER")
        for ids in (["3172", "3170", "3171"], ["3171", "3173", "3170", "3172"]):
            for titles in ([spells[SKILL_KEYS[i]] for i in ids],
                           ["五杀摇滚 · " + SKILL_KEYS[i] + "技能" for i in ids]):
                assert matcher.resolve_row([matcher.exact(t) for t in titles], titles) == ids
        for row in recommend(bundle, hid, list(SKILL_KEYS), pure_mode=True):
            key, title, text = pick_text(row)
            assert key == SKILL_KEYS[row["id"]] and title == spells[key] and not row["skill_priority"]
            raw = bundle.raw["stats"][hid].get(row["id"])
            if raw:
                count["small" if raw[0] < 3000 else "large"] += 1
                assert f"{raw[1] / raw[0]:.2%}" in text and f"{raw[0]:,}人次" in text
                assert ("小样本" in text) == (raw[0] < 3000)
            else:
                missing.add((hid, key))
                assert "暂无" in text and "%" not in text
        destiny = aramhex.destiny_items(hid)
        assert bool(destiny) == (hid != "234")
        assert [(r["games"], r["wins"], r["item"]) for r in destiny] == [
            (n, wins, str(i)) for n, wins, i, *_ in bundle.raw["builds"].get(hid, [])]
        for r in destiny:
            assert r["pooled"] == (hid in {"267", "432", "497"})
            builds["small" if r["low_sample"] else "large"] += 1
    print("Exact titles", len(names) * len(bundle.heroes()), "skill samples", dict(count),
          "missing", sorted(missing), "first item samples", dict(builds))
    assert count == {"small": 318, "large": 369} and builds == {"small": 26, "large": 277}
    assert missing == {("126", "R"), ("523", "W"), ("523", "E"), ("60", "R"), ("76", "R")}


def _live(store, **changes):
    from haikesi.live import parse_live

    active = {"riotId": "synthetic#test", "level": 3}
    data = {"activePlayer": active, "allPlayers": [{"riotId": active["riotId"], "team": "ORDER",
            "championId": 145, "items": []}], "gameData": {"gameTime": 12}}
    data.update(changes)
    return parse_live(data, "145", store)


@pytest.mark.parametrize("name, evidence", [
    ("K/DA", {"starCards": 4, "reward": 3081}),
    ("心之钢", {"stickers": [1029, 3081]}),
    ("真实伤害", {"teamAnvil": "prismatic", "towerKills": 1}),
    ("执事乐队", {"extraGold": 250}),
    ("迪斯科", {"danceGold": 250}),
    ("比特狂飙", {"reviveTokens": 4, "revived": True}),
    ("彼岸灵花", {"candle": 1, "shield": 100}),
    ("咖啡甜心", {"healthRelic": True}),
    ("小蜜蜂", {"honey": 3086, "name": "小蜜蜂！！！"}),
    ("超级粉丝", {"levelCap": 21, "extraAugment": 3081}),
])
def test_unconfirmed_season_events_never_fabricate_picks_or_gold(bundle, name, evidence):
    # These side channels have no verified live field in the client. Inject
    # plausible conflicting hints and ensure the observable snapshot wins.
    event = {"EventName": name, "augmentId": 3081, **evidence}
    observed = {"riotId": "synthetic#test", "currentGold": 1300, "level": 3}
    base = _live(bundle, activePlayer=observed)
    hints = {"events": {"Events": [event, event]}, "seasonStar": name}
    assert _live(bundle, activePlayer=observed, **hints) == base
    observed["selectedAugmentIds"] = [1029]
    result = _live(bundle, activePlayer=observed, **hints)
    assert result["augments"] == ["1029"] and result["gold"] == 1300
    if name == "K/DA":
        observed["selectedAugmentIds"].append(3081)
        assert _live(bundle, activePlayer=observed, **hints)["augments"] == ["1029", "3081"]


@pytest.mark.parametrize("source", ["activePlayer", "local"])
def test_superfans_extra_selection_kept_separate_from_regular_rounds(bundle, source):
    from haikesi.rounds import RoundTracker

    tracker = RoundTracker(bundle)
    picks = [3081, 1029, 3086, 1373]
    for level in (19, 20, 21):
        if level == 21:
            picks.append(1030)
        active = {"riotId": "synthetic#test"}
        local = {**active, "team": "ORDER", "championId": 145, "items": []}
        player = active if source == "activePlayer" else local
        player.update(level=level, selectedAugmentIds=list(picks))
        data = _live(bundle, activePlayer=active, allPlayers=[local])
        assert data["level"] == level and data["augments"] == list(map(str, picks))
        tracker.sync(("test", "1450"), "145", data["augments"], data)
        assert tracker.picks == tuple(data["augments"]) and tracker.qualities is None


def test_special_offers_and_column_replacement_use_real_card_callback(bundle):
    from haikesi.controller import present_offer
    from haikesi.vision.detector import Offer
    from haikesi.vision.window import Rect

    cards = [Mock() for _ in range(4)]
    companion = Mock()

    def show(ids):
        boxes = [(200 + 375 * i, 430, 500 + 375 * i, 475) for i in range(len(ids))]
        offer = Offer(ids, [""] * len(ids), [100] * len(ids), boxes)
        for card in cards:
            card.reset_mock()
        present_offer(cards, bundle, "145", offer, (), Rect(0, 0, 1920, 1080), companion, pure_mode=True)
        for card in cards[len(ids):]:
            card.hide.assert_called_once()
        rows = [card.present.call_args.args[0] for card in cards[:len(ids)]]
        assert [r["id"] for r in rows] == ids
        assert not any(r.get("preferred") or r.get("overall_win") for r in rows)
        return rows

    # Music Maestro. A fourth column coming in late must not reorder the other three.
    ids = ["1029", "3081", "3086", "1373"]
    partial = show(ids[:3] + [None])
    full = show(ids)
    assert partial[-1]["pending"] and full[:3] == partial[:3]
    # Command Line. Replace just one gold card by a prismatic card.
    upgraded = show(["1029", "1030", "3086"])
    assert upgraded[0] == full[0] and upgraded[2] == full[2]
    assert upgraded[1]["rarity"] == "prismatic"
    # Historical first-prismatic event. Only assert what the example cards show.
    assert all(row["rarity"] == "prismatic" for row in show(["1030", "1058", "1004"]))
    # Pentakill. Neither event-specific keys nor the marker are ordinary picks.
    for skills, keys in [(["3171", "3170", "3172"], "WQE"), (["3173", "3170", "3172", "3171"], "RQEW")]:
        assert "".join(row["skill_key"] for row in show(skills)) == keys
        companion.record_choices.assert_called_with("145", [])
    show(["3176", "3171", "3172"])
    companion.record_choices.assert_called_with("145", [])
    companion.advise.assert_not_called()


def test_render_all_heroes_in_an_isolated_offscreen_process():
    subprocess.run([sys.executable, "-B", "-m", "tests.test_30_coverage"],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=100,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1"))


def _render_all(app, store):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    from haikesi.tab_panel import TabPanel
    from haikesi.vision.window import Rect

    class InspectTab(TabPanel):
        """Collect text actually passed to the painter while rendering the full widget."""
        def _draw(self, painter, text, icon):
            def record(value, x, y, width, size, *args, **kwargs):
                assert 0 <= x < x + width <= self._base_size()[0]
                assert size / 2 <= y <= self._base_size()[1] - size / 2
                self.labels.append(value)
                text(value, x, y, width, size, *args, **kwargs)

            super()._draw(painter, record, icon)

    catalog, heroes, ranks = store.augments(), store.heroes(), store.hero_rank()
    panel = InspectTab()
    panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    rect = Rect(0, 0, 1920, 1080)

    def draw(hid, picks, history):
        panel.labels = []
        panel.present(store, hid, rect, picks, history)
        app.processEvents()
        assert panel.isVisible() and panel._hero.id == hid
        image = QImage(panel.size(), QImage.Format.Format_ARGB32)
        image.fill(0)
        panel.labels.clear()
        panel.render(image)
        assert not image.isNull() and image.pixelColor(24, 24).alpha() > 200
        assert image.pixelColor(24, image.height() - 24).alpha() > 200
        assert len({image.pixel(x, 35) for x in range(10, image.width() - 10)}) > 8
        assert heroes[hid]["name"] in panel.labels and "英雄优选" in panel.labels

    try:
        count = Counter()
        for hid, hero in heroes.items():
            best = ranks[hid]["top_augments"][:3]
            draw(hid, best[:1], [catalog[best[0]]["rarity"]])
            assert panel._best == best and panel._odds and panel._pairs
            assert all(catalog[k]["name"] in panel.labels for k in best)
            assert "已选" in panel.labels and "第 2 轮品质概率" in panel.labels
            assert all(f"{x:.1f}%" in panel.labels for x in panel._odds)
            assert hero["icon"] in panel._icons
            for k in best + [panel._anchor] + [b for _, b, *_ in panel._pairs]:
                assert catalog[k]["icon"] in panel._icons, (hid, k)
            count["selected_anchor" if panel._anchor in panel._picks else "top_three_fallback"] += 1
        # A missing portrait, missing rank and incomplete path should never show
        # the previous champion's recommendations or stale probabilities.
        with patch.object(store, "hero_detail", return_value={}), patch.object(store, "hero_rank", return_value={}), \
             patch.object(store, "icon_path", return_value=None):
            draw("145", [], None)
            assert not panel._best and not panel._pairs and not panel._odds
            assert "暂无该英雄的优选数据" in panel.labels and "尚未识别完整轮次" in panel.labels
        print("Tab rendered offscreen at 1920x1080", len(heroes), dict(count))
    finally:
        panel.close()


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt

    guard = _block_network()
    app = _qt()
    assert app.platformName() == "offscreen"
    with TemporaryDirectory() as root:
        _render_all(app, _store(Path(root)))
    assert not guard["attempts"]
