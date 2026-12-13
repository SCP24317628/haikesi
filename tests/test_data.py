from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from haikesi.data import (DataError, DataStore, Cancelled, URLS, parse_augments, parse_hero_detail,
                         parse_hero_rank, parse_augment_rank, rate, validate_url, atomic_json, stale)
from haikesi.recommendation import recommend


def odp(fields):
    return {"code": 0, "data": {"_fieldValues": {"R1": json.dumps(fields)}}}


def detail(hero="157"):
    return odp({"dtstatdate": "20261206", "augment_json_irank":
                f"255:2|{hero}|1001|255|0.21|S#1|{hero}|1002|255|0.1|S#3|{hero}|1003|255||A&"
                f"kGold:2|{hero}|1001|kGold|0.21|S#1|{hero}|1002|kGold|0.1|S#3|{hero}|1003|kGold||A",
                "skill_json": json.dumps({"1": {"qwe": "1&3&2", "qwe_s": "3869", "qwe_w": "5552",
                    "sks": {"1": {"sk": "1&2&3&1&1&4", "sk_s": "1312", "sk_w": "5578"}}}}),
                "itemcore_json": json.dumps({"1": {"itemcore": "3031&3153&6333", "winrate": "6172", "showrate": "699"},
                                               "2": {"itemcore": "3031&3006&6333", "winrate": None, "showrate": ""}}),
                "itemone_json": json.dumps({"1": {"itemone": "3031", "winrate": 5000, "showrate": 2000}}),
                "itemout": "1042,3113$0.0531$0.5576", "itemshoes": "3006$0.33$0.54",
                "itemover_rec": "1_3006,3031,3153_0.15_0.53", "championid_json": "17|0.51|0.1|1"})


class ParserTests(unittest.TestCase):
    def test_skill_pick_rates_are_not_counts(self):
        parsed = parse_hero_detail(detail(), "157")
        row = parsed["skills"][0]
        self.assertEqual(row["max"], ["Q", "E", "W"])
        self.assertAlmostEqual(row["pick"], .3869)
        self.assertAlmostEqual(row["sequences"][0]["pick"], .1312)
        self.assertNotIn("games", row)
        self.assertNotIn("games", row["sequences"][0])

    def test_missing_is_not_zero(self):
        parsed = parse_hero_detail(detail())
        self.assertIsNone(parsed["builds"]["core"][1]["win"])
        self.assertIsNone(parsed["builds"]["core"][1]["pick"])
        self.assertIsNone(parsed["augments"][2]["pick"])
        self.assertEqual(rate(0), 0)
        self.assertIsNone(rate(None))

    def test_both_ranking_scopes_preserved(self):
        a = parse_hero_detail(detail())["augments"][0]
        self.assertEqual((a["overall_rank"], a["rank"], a["overall_tier"], a["tier"]), (2, 2, "S", "S"))
        self.assertNotIn("win", a)

    def test_no_inferred_grade(self):
        d = parse_hero_detail(odp({"augment_json": "kGold:1|157|1001|kGold|0.21"}))
        self.assertIsNone(d["augments"][0]["tier"])

    def test_wrong_hero_rejected(self):
        with self.assertRaises(DataError):
            parse_hero_detail(detail(), "17")

    def test_bad_ratios_rejected(self):
        for value in ("nan", "inf", -0.1, 1.1, True, "garbage"):
            with self.subTest(value=value), self.assertRaises(DataError):
                rate(value)

    def test_static_rarity_is_not_overridden(self):
        parsed = parse_augments([{"augmentID": 2078, "name_cn": "连锁反应", "mode": "KIWI", "level": "kPrismatic"}])
        self.assertEqual(parsed["2078"]["rarity"], "prismatic")

    def test_overall_rank_semantics(self):
        date, rows = parse_augment_rank(odp({"dtstatdate": "20261206", "augmentlist": "1001_255_0.2041_69_0_0.5107_135_-1_223,50"}))
        self.assertEqual(date, "2026-12-06")
        self.assertEqual(rows["1001"]["win"], .5107)
        self.assertEqual(rows["1001"]["pick"], .2041)
        self.assertEqual(rows["1001"]["best_heroes"], ["223", "50"])

    def test_ordered_rank_lists_use_official_columns_and_limits(self):
        _, heroes = parse_hero_rank(odp({
            "listcollect": "157_1_未变化_0.54_0.14_223,36_1_0.3_0.1_0.2_3078,1077,3131,1010_9999"}))
        _, augments = parse_augment_rank(odp({
            "augmentlist": "1001_255_0.2_1_0_0.5_1_0_223,36,50,5,412,875,157_9999"}))
        self.assertEqual(heroes["157"]["top_augments"], ["3078", "1077", "3131"])
        self.assertEqual(augments["1001"]["best_heroes"], ["223", "36", "50", "5", "412", "875"])

    def test_optional_rank_lists_ignore_invalid_and_duplicate_ids(self):
        _, heroes = parse_hero_rank(odp({
            "listcollect": "157_1_未变化_0.54_0.14_x_1_2_3_4_0,, 3129 ,3129,-1,bad,01,1013"}))
        _, augments = parse_augment_rank(odp({
            "augmentlist": "1001_255_0.2_1_0_0.5_1#1002_255_0.3_2_0_0.6_2_0_12,0,12,31,1.0,1e7,12345678901"}))
        self.assertEqual(heroes["157"]["top_augments"], ["3129", "1013"])
        self.assertEqual(augments["1001"]["best_heroes"], [])
        self.assertEqual(augments["1002"]["best_heroes"], ["12", "31"])

    def test_hero_date_is_not_fabricated(self):
        date, rows = parse_hero_rank(odp({"listcollect": "157_1_未变化_0.54_0.14"}))
        self.assertIsNone(date)
        self.assertEqual(rows["157"]["win"], .54)
        self.assertEqual(rows["157"]["top_augments"], [])

    def test_empty_or_changed_schema_rejected(self):
        for raw in ({"code": 905}, odp({}), odp({"augmentlist": "x_y"})):
            with self.subTest(raw=raw), self.assertRaises(DataError):
                parse_augment_rank(raw)

    def test_build_fields(self):
        d = parse_hero_detail(detail())
        self.assertAlmostEqual(d["builds"]["core"][0]["win"], .6172)
        self.assertAlmostEqual(d["builds"]["core"][0]["pick"], .0699)
        self.assertEqual(d["builds"]["other"][0]["items"], ["3031"])
        self.assertEqual(d["builds"]["start"][0]["items"], ["1042", "3113"])


class NetworkPolicyTests(unittest.TestCase):
    def test_explicit_allowlist(self):
        validate_url(URLS["heroes"])
        validate_url("https://game.gtimg.cn/images/lol/act/img/item/3031.png")
        for url in ("http://game.gtimg.cn/images/lol/act/img/item/1.png",
                    "https://game.gtimg.cn.attacker.example/images/lol/act/img/item/1.png",
                    "https://game.gtimg.cn@attacker.example/images/lol/act/img/item/1.png",
                    "https://metric.huya.com/", "https://raw.githubusercontent.com/czgreat/aramhex-data/main/latest.json",
                    "https://mlol.qt.qq.com/go/other", "https://game.gtimg.cn/images/lol/act/img/../secret.json",
                    "https://game.gtimg.cn/images/lol/act/img/%2e%2e/secret.json"):
            with self.subTest(url=url), self.assertRaises(DataError):
                validate_url(url)

    def test_redirect_uses_same_policy(self):
        from haikesi.data import _Redirect
        with self.assertRaises(DataError):
            _Redirect().redirect_request(None, None, 302, "", {}, "https://evil.example/data.json")


class FakeClient:
    def __init__(self, cancel=None, bad_hero=False):
        self.calls = []
        self.cancel = cancel
        self.bad_hero = bad_hero

    def fetch(self, url, cancel, max_bytes=0):
        if cancel.is_set():
            raise Cancelled()
        return b"\x89PNG\r\n\x1a\n" + b"test image fixture"

    def json(self, url, cancel):
        self.calls.append(url)
        if cancel.is_set():
            raise Cancelled()
        if "rune_rank" in url:
            return odp({"dtstatdate": "20261206", "augmentlist": "1001_255_0.2_1_0_0.5_1_0_157"})
        if "hero_list" in url:
            return {"hero": [{"heroId": "157", "title": "亚索", "name": "疾风剑豪", "alias": "Yasuo"}], "version": "16.23"}
        if "kiwi_augments" in url:
            return [{"augmentID": i, "name_cn": f"强化{i}", "mode": "KIWI", "level": "kGold"} for i in (1001, 1002, 1003)]
        if "items.js" in url:
            return {"items": [{"itemId": "3031", "name": "无尽之刃", "total": "3600"}], "version": "16.23"}
        if "hero_rank_v2" in url:
            return odp({"listcollect": "157_1_未变化_0.54_0.14"})
        if "championid" in url:
            if self.cancel:
                self.cancel.set()
                raise Cancelled()
            if self.bad_hero:
                return {"code": 500}
            return detail()
        raise AssertionError(url)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = DataStore(self.root / "bundled", self.root / "cache")
        self.store.client = FakeClient()

    def tearDown(self):
        self.temp.cleanup()

    def test_complete_update_and_provenance(self):
        self.assertTrue(self.store.due())
        result = self.store.update(threading.Event())
        self.assertTrue(result["complete"])
        self.assertFalse(self.store.due())
        self.assertEqual(self.store.metadata("hero_rank")["date_basis"], "request")
        self.assertEqual(self.store.metadata("hero_rank")["stat_date"], "2026-12-06")
        self.assertIsNone(self.store.metadata("hero_rank")["patch"])
        self.assertEqual(self.store.metadata("heroes")["patch"], "16.23")
        self.assertEqual(self.store.hero_detail("157")["skills"][0]["pick"], .3869)

    def test_cancel_resume_keeps_completed_resources(self):
        cancel = threading.Event()
        self.store.client = FakeClient(cancel=cancel)
        result = self.store.update(cancel)
        self.assertTrue(result["cancelled"])
        self.assertTrue(self.store.heroes())
        self.assertFalse(self.store.metadata("hero_157"))
        client = FakeClient()
        self.store.client = client
        result = self.store.update(threading.Event())
        self.assertTrue(result["complete"])
        self.assertEqual(len(client.calls), 2)  # Current date + only the unfinished hero.

    def test_failed_update_preserves_previous_resource(self):
        self.store.update(threading.Event())
        before = (self.store.cache / "hero_157.json").read_bytes()
        self.store.client = FakeClient(bad_hero=True)
        result = self.store.update(threading.Event())
        self.assertFalse(result["complete"])
        self.assertEqual((self.store.cache / "hero_157.json").read_bytes(), before)

    def test_corrupt_cache_falls_back_to_bundle(self):
        self.store.update(threading.Event())
        self.store.bundled.mkdir()
        source = self.store.cache / "heroes.json"
        (self.store.bundled / "heroes.json").write_bytes(source.read_bytes())
        source.write_text('{"schema_version":1,"data":{},"metadata":{}}')
        fresh = DataStore(self.store.bundled, self.store.cache)
        self.assertEqual(fresh.heroes()["157"]["name"], "亚索")

    def test_legacy_rank_cache_is_enriched_in_memory_only(self):
        hero_url = "https://mlol.qt.qq.com/go/battle_info/odp_proxy/fuwen_aram_hero_rank_v2"
        raw = odp({"listcollect": "157_1_未变化_0.54_0.14_x_1_2_3_4_3078,1077,3131"})
        old = {"157": {"rank": 1, "win": .54, "pick": .14}}
        self.store._save("hero_rank", raw, old, hero_url, requested_date="2026-12-07")
        raw = odp({"dtstatdate": "20261208", "augmentlist": "1001_255_0.2_1_0_0.5_1_0_223,36,50,5,412,875"})
        old_aug = {"1001": {"pick": .2, "pick_rank": 1, "win": .5, "win_rank": 1}}
        self.store._save("augment_rank", raw, old_aug, URLS["augment_rank"], "2026-12-08")
        # Cache wins an exact tie and a newer observation. It must not borrow
        # any lists from the bundled copy when the optional fields are absent.
        bundled = DataStore(self.root / "empty", self.store.bundled)
        bundled._save("hero_rank", {}, {"157": {**old["157"], "top_augments": ["9999"]}},
                      hero_url, requested_date="2026-12-07")
        bundled._save("augment_rank", {}, {"1001": {**old_aug["1001"], "best_heroes": ["999"]}},
                      URLS["augment_rank"], "2026-12-07")
        before = {p: p.read_bytes() for p in self.store.cache.glob("*.json")}
        fresh = DataStore(self.store.bundled, self.store.cache)
        self.assertEqual(fresh.hero_rank()["157"]["top_augments"], ["3078", "1077", "3131"])
        self.assertEqual(fresh.augment_rank()["1001"]["best_heroes"], ["223", "36", "50", "5", "412", "875"])
        fresh.hero_rank()["157"]["top_augments"].clear()
        self.assertEqual(fresh.hero_rank()["157"]["top_augments"][0], "3078")
        self.assertEqual(fresh._resource("hero_rank")["data"], old)
        self.assertEqual(fresh._resource("augment_rank")["data"], old_aug)
        self.assertEqual({p: p.read_bytes() for p in self.store.cache.glob("*.json")}, before)

    def test_legacy_rank_rejects_unrelated_or_broken_raw_but_keeps_verified_statistics(self):
        old = {"1001": {"pick": .2, "pick_rank": 1, "win": .5, "win_rank": 1}}
        record = "1001_255_0.2_1_0_0.5_1_0_223,36,50"
        for raw in (None, {"code": 500}, odp({"dtstatdate": "20261209", "augmentlist": record}),
                    odp({"augmentlist": record.replace("0.5", "0.8")}),
                    odp({"augmentlist": record.replace("1001", "1002")})):
            with self.subTest(raw=raw):
                self.store._save("augment_rank", raw, old, URLS["augment_rank"], "2026-12-08")
                fresh = DataStore(self.store.bundled, self.store.cache)
                self.assertEqual(fresh.augment_rank()["1001"], {**old["1001"], "best_heroes": []})

    def test_bad_legacy_rank_hash_cannot_be_repaired_from_raw(self):
        raw = odp({"augmentlist": "1001_255_0.2_1_0_0.5_1_0_223,36,50"})
        old = {"1001": {"pick": .2, "pick_rank": 1, "win": .5, "win_rank": 1}}
        self.store._save("augment_rank", raw, old, URLS["augment_rank"], "2026-12-08")
        path = self.store.cache / "augment_rank.json"
        env = json.loads(path.read_text(encoding="utf-8"))
        env["metadata"]["sha256"] = "0" * 64
        atomic_json(path, env)
        self.assertEqual(DataStore(self.store.bundled, self.store.cache).augment_rank(), {})

    def test_unknown_resource_paths_rejected(self):
        for key in ("../secret", "hero_../1", "C:/tokens"):
            with self.assertRaises(DataError):
                self.store.metadata(key)

    def test_recommendation_same_order_and_official_only(self):
        self.store.update(threading.Event())
        rows = recommend(self.store, "157", ["1001", "1002", "1003"])
        self.assertEqual([r["id"] for r in rows], ["1001", "1002", "1003"])
        self.assertEqual([r["preferred"] for r in rows], [False, True, False])
        self.assertFalse(any("score" in row or "hero_win" in row for row in rows))
        self.assertEqual(rows[0]["overall_win"], .5)

    def test_partial_offer_or_unknown_hero_has_no_preferred(self):
        self.store.update(threading.Event())
        for hero, candidates in (("157", ["1001", None, "1003"]), (None, ["1001", "1002", "1003"]),
                                  ("157", ["1001", "1001", "1003"])):
            self.assertFalse(any(r["preferred"] for r in recommend(self.store, hero, candidates)))

    def test_same_rarity_fallback_and_cross_rarity_rejection(self):
        self.store.update(threading.Event())
        data = self.store._loaded["hero_157"]["data"]
        for row in data["augments"]:
            row["overall_rank"] = None
        self.assertTrue(recommend(self.store, "157", ["1001", "1002", "1003"])[1]["preferred"])
        data["augments"][2]["rarity"] = "silver"
        self.assertFalse(any(r["preferred"] for r in recommend(self.store, "157", ["1001", "1002", "1003"])))

    def test_stale_uses_observation_not_download(self):
        self.assertTrue(stale({"stat_date": "2026-12-01", "fetched_at": "2026-12-07T00:00:00Z"},
                              datetime(2026, 12, 7, tzinfo=timezone.utc)))


class FrozenTencentSnapshotTests(unittest.TestCase):
    def test_both_ranking_snapshots_parse_identically_and_match_manifest(self):
        root = Path(__file__).resolve().parents[1] / "resources" / "tencent"
        if not (root / "snapshot_manifest.json").is_file():
            self.skipTest("Fresh Tencent snapshot has not been collected")
        manifest = json.loads((root / "snapshot_manifest.json").read_text(encoding="utf-8"))
        for key, parser in (("hero_rank", parse_hero_rank), ("augment_rank", parse_augment_rank)):
            with self.subTest(key=key):
                path = root / (key + ".json")
                content = path.read_bytes()
                env = json.loads(content)
                parsed = parser(env["raw"])[1]
                self.assertEqual(parsed, env["data"])
                data = json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                self.assertEqual(hashlib.sha256(data).hexdigest(), env["metadata"]["sha256"])
                entry = manifest["resources"][path.name]
                self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])
                self.assertEqual(len(content), entry["size"])

    def test_all_downloaded_hero_details_parse_identically(self):
        root = Path(__file__).resolve().parents[1] / "resources" / "tencent"
        files = [p for p in root.glob("hero_*.json") if p.stem != "hero_rank"]
        if not files:
            self.skipTest("Fresh Tencent snapshot has not been collected")
        for path in files:
            with self.subTest(path=path.name):
                envelope = json.loads(path.read_text(encoding="utf-8"))
                parsed = parse_hero_detail(envelope["raw"], path.stem[5:])
                self.assertEqual(parsed, envelope["data"])
                self.assertTrue(all("games" not in r for r in parsed["skills"]))
                self.assertTrue(all("win" not in r for r in parsed["augments"]))


if __name__ == "__main__":
    unittest.main()
