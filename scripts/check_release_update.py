"""Measure the real Qt update button with isolated state. No game, hotkeys or screen access."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from haikesi import __version__
from haikesi.app import MainWindow
from haikesi.controller import Controller
from haikesi.data import DataStore, RateLimited, UPDATE_BUDGET
from haikesi.main import _qt
from haikesi.runtime import Settings, resources


def check(app, case, bundle, home):
    store = DataStore(bundle, home / "cache")
    settings = Settings(home)
    settings.values.update(auto_update=False, manual_hero="51")
    view = MainWindow(store, settings)
    controller = Controller(view, store, settings, resources(), home, offline=case == "offline")
    view.show()
    app.processEvents()
    before = store.metadata("augment_rank").get("stat_date")
    response = {}
    controller.events.updated.connect(response.update)
    requests = []
    release, finished = threading.Event(), threading.Event()
    original = store.client.fetch

    def fetch(url, *args, **kwargs):
        requests.append(url.rsplit("/", 1)[-1])
        if case == "stalled":
            release.wait(35)
            finished.set()
            return json.loads((bundle / "augment_rank.json").read_bytes())["raw"]
        if case == "disconnected":
            raise OSError("simulated connection loss")
        if case == "limited":
            raise RateLimited("429")
        if case in ("offline", "queued"):
            raise AssertionError("unexpected network request")
        return original(url, *args, **kwargs)

    if case == "stalled":
        store.client.json = fetch
    else:
        store.client.fetch = fetch
    if case == "queued":
        controller.state.in_game = True
    button = view.update_button
    try:
        if not button.isEnabled():
            raise RuntimeError("button disabled before test")
        start = time.monotonic()
        button.click()
        busy = not button.isEnabled()
        button.click()  # Disabled button must ignore duplicates.
        while controller.updating and time.monotonic() - start < 32:
            app.processEvents()
            time.sleep(.005)
        app.processEvents()
        elapsed = time.monotonic() - start
        release.set()
        late = case != "stalled" or finished.wait(2)
        app.processEvents()
        phase = view.download.property("phase")
        result = {key: response[key] for key in (
            "complete", "cancelled", "rate_limited", "timed_out", "stat_date",
            "hero_count", "hero_cached", "hero_total", "icons_downloaded") if key in response}
        errors = response.get("errors", {})
        result["errors"] = len(errors)
        expected = {"offline": "offline", "queued": "queued", "stalled": "error",
                    "disconnected": "error", "limited": "error"}.get(case, "success")
        record = dict(case=case, before=before, elapsed=round(elapsed, 3), phase=phase,
                      text=view.download.text(), button=button.text(), enabled=button.isEnabled(),
                      requests=len(requests), disabled_during_check=busy, result=result)
        ok = (phase == expected and busy and elapsed <= 30 and not controller.updating
              and not view.progress_bar.isVisible())
        if expected == "success":
            fresh = DataStore(bundle, home / "cache")
            date = result.get("stat_date")
            heroes = fresh.heroes()
            verified = sum(fresh.metadata("hero_" + h).get("stat_date") == date
                           and fresh.hero_detail(h).get("date") == date for h in heroes)
            missing_icons = sum(not fresh.icon_path(url) for url in fresh.referenced_icons())
            record.update(verified_heroes=verified, missing_icons=missing_icons)
            ok = (ok and date and result.get("complete") and verified == len(heroes) > 0 and not errors
                  and verified == result.get("hero_count") and button.isEnabled() and not fresh.due()
                  and missing_icons == 0 and not (home / "cache" / "_update_pending.json").exists())
            if case == "repeat":
                ok = ok and result.get("hero_cached") == verified and len(requests) == 5
        else:
            unchanged = (store.due() and store.metadata("augment_rank").get("stat_date") == before
                         and not (home / "cache" / "augment_rank.json").exists())
            record["cache_unchanged"] = unchanged
            ok = ok and unchanged and not result.get("complete")
            if expected == "error":
                ok = ok and button.isEnabled() and len(requests) == 1
            else:
                ok = ok and not requests and not button.isEnabled()
            if case == "limited":
                ok = ok and result.get("rate_limited")
            if case == "stalled":
                record["late_response_returned"] = late
                ok = ok and late and result.get("timed_out") and elapsed >= UPDATE_BUDGET
        record["passed"] = bool(ok)
        return record
    finally:
        release.set()
        view.close()
        app.processEvents()
        for key in controller.shortcuts:
            app.removeNativeEventFilter(key)
        view.deleteLater()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Contact Tencent's official sources")
    parser.add_argument("--old-bundle", type=Path, help="An older, read-only snapshot for cross-day coverage")
    args = parser.parse_args()
    if args.old_bundle and not args.live:
        parser.error("--old-bundle requires --live")
    if args.output.exists():
        parser.error("Choose an unused report path")
    app = _qt()
    if app.platformName() != "offscreen":
        raise RuntimeError("Offscreen Qt required")
    bundle = resources() / "tencent"
    runs = []
    if args.live:
        runs.append(("bundled", bundle, "new"))
        if args.old_bundle:
            runs.append(("cross-day", args.old_bundle, "old"))
        runs.append(("repeat", args.old_bundle or bundle, "old" if args.old_bundle else "new"))
    runs.extend((case, bundle, case) for case in ("offline", "queued", "disconnected", "limited", "stalled"))
    report = {"version": __version__, "started": datetime.now().astimezone().isoformat(timespec="seconds"),
              "offscreen": True, "live": args.live, "cases": []}
    with (tempfile.TemporaryDirectory(prefix="haikesi-update-") as tmp,
          patch.object(Controller, "poll_game", return_value=None),
          patch.object(Controller, "apply_settings", return_value=None),
          patch("haikesi.controller.win.find_game_window", return_value=None),
          patch("haikesi.controller.VisionLoop")):
        for case, snapshot, subdir in runs:
            record = check(app, case, snapshot, Path(tmp) / subdir)
            report["cases"].append(record)
            print(json.dumps(record, ensure_ascii=False), flush=True)
    report["passed"] = all(row["passed"] for row in report["cases"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
