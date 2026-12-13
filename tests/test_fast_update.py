"""Desktop update deadlines, resumable downloads and same-day reuse."""
import json
import hashlib
import threading
import time
from unittest.mock import Mock, patch

import pytest

from haikesi.controller import Controller
from haikesi.data import DataStore, RateLimited, UPDATE_BUDGET, atomic_json
from test_controller import harness
from test_data import FakeClient, detail, odp


def refresh(store, budget=3, **kwargs):
    return store.update(threading.Event(), deadline=time.monotonic() + budget, **kwargs)


def test_same_day_without_a_pending_file_skips_only_verified_details(tmp_path):
    bundle = tmp_path / "bundle"
    source = DataStore(bundle, bundle, client=FakeClient())
    assert refresh(source)["complete"]
    target = DataStore(bundle, tmp_path / "cache", client=FakeClient())
    result = refresh(target)
    assert result["complete"] and result["hero_cached"] == result["hero_count"] == 1
    assert len(target.client.calls) == 5
    assert not any("championid=" in url for url in target.client.calls)
    assert not (target.cache / "hero_157.json").exists()


@pytest.mark.parametrize("damage", ["hash", "actual_date", "missing"])
def test_same_day_repairs_a_bad_or_missing_hero_despite_resume_marker(tmp_path, damage):
    store = DataStore(tmp_path / "bundle", tmp_path / "cache", client=FakeClient())
    assert refresh(store)["complete"]
    path = store.cache / "hero_157.json"
    if damage == "missing":
        path.unlink()
    else:
        obj = json.loads(path.read_text("utf-8"))
        if damage == "hash":
            obj["metadata"]["sha256"] = "0" * 64
        else:
            obj["metadata"]["stat_date"] = "2026-12-05"
        atomic_json(path, obj)
    atomic_json(store.cache / "_update_pending.json", {"target_date": "2026-12-06", "done": ["hero_157"]})
    fresh = DataStore(store.bundled, store.cache, client=FakeClient())
    result = refresh(fresh)
    assert result["complete"] and not result["hero_cached"]
    assert "championid=157" in fresh.client.calls[-1]


class TwoHeroes(FakeClient):
    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.slow = False

    def json(self, url, cancel):
        if "championid=17" in url:
            self.calls.append(url)
            if self.slow:
                self.release.wait(3)  # A server that completely ignores cancellation.
            return detail("17")
        result = super().json(url, cancel)
        if "hero_list" in url:
            result["hero"].append({"heroId": "17", "title": "提莫", "alias": "Teemo"})
        return result


def test_hero_timeout_preserves_checkpoint_and_late_response_cannot_overwrite(tmp_path):
    client = TwoHeroes()
    store = DataStore(tmp_path, tmp_path / "cache", client=client)
    client.slow = True
    started = time.monotonic()
    try:
        result = refresh(store, .35, priority_hero="157")
        assert time.monotonic() - started < 1.5
        assert result["timed_out"] and not result["complete"] and not result["cancelled"]
        assert result["hero_count"] == 1 and result["hero_total"] == 2
        assert store.due() and (store.cache / "_update_pending.json").exists()
        assert not (store.cache / "hero_17.json").exists()
        assert (store.cache / "hero_157.json").exists()
        client.slow = False
        client.calls.clear()
        result = refresh(store)
        assert result["complete"] and result["hero_cached"] == 1
        assert len(client.calls) == 2 and "championid=17" in client.calls[-1]
        assert not store.due()
    finally:
        client.release.set()


@pytest.mark.parametrize("blocked", ["first", "icon"])
def test_no_late_publish_on_network_timeout(tmp_path, blocked):
    release = threading.Event()
    returned = threading.Event()
    client = FakeClient()
    store = DataStore(tmp_path, tmp_path / "cache", client=client)

    def stall(*args, **kwargs):
        release.wait(3)
        returned.set()
        return b"\x89PNG\r\n\x1a\nlate" if blocked == "icon" else FakeClient().json(*args, **kwargs)

    setattr(client, "fetch" if blocked == "icon" else "json", stall)
    try:
        result = refresh(store, .25)
        assert result["timed_out"] and not result["complete"] and store.due()
    finally:
        release.set()
    assert returned.wait(1)
    assert not (store.cache / ("icon_manifest.json" if blocked == "icon" else "augment_rank.json")).exists()


def test_rate_limit_stops_downloads_without_success_or_auto_resume(tmp_path):
    client = FakeClient()
    client.json = Mock(side_effect=RateLimited("429"))
    store = DataStore(tmp_path, tmp_path / "cache", client=client)
    result = refresh(store)
    assert result["rate_limited"] and not result["complete"] and not result["cancelled"]
    assert store.due() and client.json.call_count == 1


def test_new_day_does_not_publish_old_hero_as_new(tmp_path):
    store = DataStore(tmp_path, tmp_path / "cache", client=FakeClient())
    assert refresh(store)["complete"]
    previous = (store.cache / "hero_157.json").read_bytes()
    original = store.client.json
    store.client.json = lambda url, c: odp({"dtstatdate": "20261207", "augmentlist": "1001_255_0.2_1_0_0.5_1"}) \
        if "rune_rank" in url else original(url, c)
    result = refresh(store)
    assert not result["complete"] and "hero_157" in result["errors"]
    assert (store.cache / "hero_157.json").read_bytes() == previous


@pytest.mark.parametrize("key,marker,empty", [
    ("augment_rank", "rune_rank", {"augmentlist": "###"}),
    ("hero_rank", "hero_rank_v2", {"listcollect": "###"}),
    ("hero_157", "championid=157", {"augment_json": "", "itemcore_json": "{}"}),
])
def test_empty_official_resource_preserves_previous_snapshot_and_success_time(tmp_path, key, marker, empty):
    store = DataStore(tmp_path, tmp_path / "cache", client=FakeClient())
    assert refresh(store)["complete"]
    path = store.cache / (key + ".json")
    previous = path.read_bytes()
    state = store.cache / "_update_state.json"
    state.unlink()
    original = store.client.json
    store.client.json = lambda url, cancel: odp({"dtstatdate": "20261206", **empty}) \
        if marker in url else original(url, cancel)
    result = store.update(threading.Event())  # force all resources to be fetched
    assert not result["complete"] and result["errors"] and not state.exists()
    assert path.read_bytes() == previous


def test_empty_but_correctly_hashed_old_cache_is_refetched(tmp_path):
    from haikesi.data import empty_detail
    store = DataStore(tmp_path / "bundle", tmp_path / "cache", client=FakeClient())
    assert refresh(store)["complete"]
    path = store.cache / "hero_157.json"
    resource = json.loads(path.read_bytes())
    resource["data"] = dict(empty_detail(), date="2026-12-06")
    canonical = json.dumps(resource["data"], sort_keys=True, separators=(",", ":")).encode()
    resource["metadata"]["sha256"] = hashlib.sha256(canonical).hexdigest()
    atomic_json(path, resource)
    fresh = DataStore(store.bundled, store.cache, client=FakeClient())
    result = refresh(fresh)
    assert result["complete"] and result["hero_cached"] == 0
    assert fresh.hero_detail("157")["augments"]


def test_ui_watchdog_releases_button_and_discards_a_late_completion():
    assert 0 < UPDATE_BUDGET < 29
    c = harness()
    c.updating = True
    c.update_deadline = time.monotonic() - 2
    c.on_updated = lambda result: Controller.on_updated(c, result)
    previous = c.cancel_update
    with patch("haikesi.controller.win.find_game_window", return_value=None):
        Controller.tick(c)
    assert previous.is_set() and not c.updating and not c.pending_update
    assert c.view.update_status.call_args.args[0] == "error"
    c.updating = True
    c.view.update_status.reset_mock()
    Controller.on_updated(c, {"request": previous, "complete": True, "updated": ["heroes"]})
    Controller.on_progress(c, {"request": previous, "key": "hero_157", "status": "updated"})
    assert c.updating
    c.view.update_status.assert_not_called()
