"""Independent failure-path audit of Tencent-only data and recommendation rules."""
from __future__ import annotations

import hashlib
import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest

from haikesi.data import (DataError, DataStore, SOURCE, Cancelled, TencentClient, _Redirect,
                         atomic_json, field_values, parse_hero_detail, parse_heroes, parse_items)
from haikesi.recommendation import recommend
from test_data import FakeClient, detail, odp


@pytest.fixture
def populated(tmp_path):
    store = DataStore(tmp_path / "bundled", tmp_path / "cache")
    store.client = FakeClient()
    assert store.update(threading.Event())["complete"]
    return store


@pytest.mark.parametrize("raw", [[], {"code": 0, "data": []}, {"code": 0, "data": "unexpected"},
                                 {"code": False, "data": {"_fieldValues": {"1": {"known": 1}}}}])
def test_malformed_api_envelope_is_a_data_error(raw):
    with pytest.raises(DataError):
        field_values(raw)


@pytest.mark.parametrize("parse,raw", [(parse_heroes, {"hero": [None]}),
                                      (parse_items, {"items": ["unexpected"]})])
def test_static_rows_changed_type_are_rejected(parse, raw):
    with pytest.raises(DataError):
        parse(raw)


@pytest.mark.parametrize("skills", [{"1": []}, {"1": {"sks": {"1": "unexpected"}}}])
def test_changed_skill_structure_is_rejected(skills):
    with pytest.raises(DataError):
        parse_hero_detail(odp({"skill_json": json.dumps(skills)}))


def test_unknown_official_equipment_is_flagged_without_rewriting_combination(populated):
    data = populated.hero_detail("157")
    assert "3153" in data["unknown_items"]
    assert data["builds"]["core"][0]["items"] == ["3031", "3153", "6333"]
    assert "unknown_items" not in populated._resource("hero_157")["data"]


def test_corrupt_icon_cache_falls_back_to_verified_bundle(populated):
    url = populated.heroes()["157"]["icon"]
    cache_icon = populated.icon_path(url)
    assert cache_icon is not None
    populated.bundled.mkdir()
    (populated.bundled / "icons").mkdir()
    target = populated.bundled / "icons" / cache_icon.name
    target.write_bytes(cache_icon.read_bytes())
    (populated.bundled / "icon_manifest.json").write_bytes((populated.cache / "icon_manifest.json").read_bytes())
    cache_icon.write_bytes(b"damaged image")
    assert populated.icon_path(url) == target
    target.write_bytes(b"also damaged")
    assert populated.icon_path(url) is None


@pytest.mark.parametrize("content", [[], {"source": SOURCE, "icons": []}])
def test_corrupt_icon_manifest_is_safely_refetched(populated, content):
    atomic_json(populated.cache / "icon_manifest.json", content)
    assert populated.update_icons(threading.Event())["downloaded"] == 1
    assert populated.icon_path(populated.heroes()["157"]["icon"])


@pytest.mark.parametrize("content", [[], {"done": [["unhashable"]]}, {"done": "unexpected"}])
def test_corrupt_pending_state_does_not_crash_updater(populated, content):
    atomic_json(populated.cache / "_update_pending.json", content)
    assert populated.update(threading.Event())["complete"]


@pytest.mark.parametrize("content", [[], {"schema_version": 1, "data": {}, "metadata": [1]}])
def test_corrupt_resource_envelope_falls_back_to_bundle(populated, content):
    populated.bundled.mkdir()
    (populated.bundled / "heroes.json").write_bytes((populated.cache / "heroes.json").read_bytes())
    atomic_json(populated.cache / "heroes.json", content)
    fresh = DataStore(populated.bundled, populated.cache)
    assert fresh.heroes()["157"]["name"] == "亚索"


@pytest.mark.parametrize("state", [[], {"last_successful_check": "invalid"},
                                   {"last_successful_check": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}])
def test_invalid_or_future_update_time_is_due(populated, state):
    atomic_json(populated.cache / "_update_state.json", state)
    assert populated.due()


def test_final_state_write_failure_does_not_report_success(populated, monkeypatch):
    from haikesi import data
    def fail_state(path, value):
        if path.name == "_update_state.json":
            raise PermissionError("read only")
        atomic_json(path, value)
    monkeypatch.setattr(data, "atomic_json", fail_state)
    events = []
    result = populated.update(threading.Event(), events.append)
    assert not result["complete"] and "update" in result["errors"]
    assert events[-1]["status"] == "error"
    assert (populated.cache / "_update_pending.json").is_file()


def test_new_bundle_supersedes_previous_version_cache_and_same_date_prefers_cache(populated):
    item = "hero_157.json"
    file = populated.cache / item
    env = json.loads(file.read_text(encoding="utf-8"))
    env["metadata"].update(stat_date="2026-12-12", patch="bundle")
    atomic_json(populated.bundled / item, env)
    assert DataStore(populated.bundled, populated.cache).metadata("hero_157")["patch"] == "bundle"
    env["metadata"]["patch"] = "cache"
    atomic_json(file, env)
    assert DataStore(populated.bundled, populated.cache).metadata("hero_157")["patch"] == "cache"


def test_resume_must_not_skip_an_old_bundled_hero_after_bad_cache(populated):
    item = "hero_157.json"
    file = populated.cache / item
    env = json.loads(file.read_text(encoding="utf-8"))
    env["metadata"].update(stat_date="2026-11-10", checked_for_stat_date="2026-11-10")
    atomic_json(populated.bundled / item, env)
    file.write_bytes(b"broken")
    atomic_json(populated.cache / "_update_pending.json",
                {"target_date": "2026-12-06", "done": ["hero_157"]})
    fresh = DataStore(populated.bundled, populated.cache)
    fresh.client = FakeClient()
    assert fresh.update(threading.Event())["complete"]
    assert any("championid=157" in url for url in fresh.client.calls)
    assert fresh.metadata("hero_157")["checked_for_stat_date"] == "2026-12-06"


def test_icon_errors_and_cached_checks_are_distinguishable(populated, monkeypatch):
    events = []
    populated.update_icons(threading.Event(), events.append)
    assert events[-1]["status"] == "cached"
    monkeypatch.setattr(populated, "icon_path", lambda url: None)
    monkeypatch.setattr(populated.client, "fetch", lambda *a, **k: b"bad")
    result = populated.update_icons(threading.Event(), events.append)
    assert result["errors"] and events[-1]["status"] == "error"


def test_rank_and_tier_are_not_mixed_between_scopes(populated):
    entry = populated._loaded["hero_157"]["data"]["augments"][0]
    entry.update(overall_rank=None, overall_tier="S", rank=2, tier="B")
    result = recommend(populated, "157", ["1001", "1002", "1003"])
    assert result[0]["tier"] == "B" and result[0]["rank_scope"] == "hero_rarity"
    entry.update(overall_rank=2, overall_tier=None)
    result = recommend(populated, "157", ["1001", "1002", "1003"])
    assert result[0]["tier"] is None and result[0]["message"] == "暂无官方数据"


def test_unrecognized_hero_prompts_selection(populated):
    result = recommend(populated, "99999", ["1001", "1002", "1003"])
    assert all(row["message"] == "请选择英雄" and not row["preferred"] for row in result)


def test_missing_rank_is_explicit_not_zero_or_silent(populated):
    entry = populated._loaded["hero_157"]["data"]["augments"][0]
    entry.update(overall_rank=None, rank=None)
    result = recommend(populated, "157", ["1001", "1002", "1003"])
    assert result[0]["rank"] is None and result[0]["message"] == "暂无官方数据"
    assert not any(row["preferred"] for row in result)


def test_fallback_priority_and_display_share_group_rank_scope(populated):
    entries = populated._loaded["hero_157"]["data"]["augments"]
    entries[0].update(overall_rank=1, rank=3)
    entries[1].update(overall_rank=2, rank=1)
    entries[2].update(overall_rank=None, rank=2)
    result = recommend(populated, "157", ["1001", "1002", "1003"])
    assert [row["rank"] for row in result] == [3, 1, 2]
    assert all(row["rank_scope"] == "hero_rarity" for row in result)
    assert result[1]["preferred"]


def test_missing_grade_does_not_trigger_group_fallback_when_total_ranks_exist(populated):
    populated._loaded["hero_157"]["data"]["augments"][0]["overall_tier"] = None
    result = recommend(populated, "157", ["1001", "1002", "1003"])
    assert not any(row["preferred"] for row in result)


def test_allowlisted_redirect_is_throttled_and_cancelled_before_request():
    calls = []
    original = urllib.request.Request("https://game.gtimg.cn/images/lol/act/img/item/1.png")
    redirected = "https://game.gtimg.cn/images/lol/act/img/item/2.png"
    handler = _Redirect(lambda: calls.append("throttled"))
    assert handler.redirect_request(original, None, 302, "", {}, redirected).full_url == redirected
    assert calls == ["throttled"]
    cancel = threading.Event()
    cancel.set()
    client = TencentClient()
    handler = _Redirect(lambda: client._throttle(cancel))
    with pytest.raises(Cancelled):
        handler.redirect_request(original, None, 302, "", {}, redirected)
