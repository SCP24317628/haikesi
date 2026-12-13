"""Build/resume a fresh Tencent-only offline snapshot and referenced icons.

Usage: python scripts/fetch_snapshot.py --output resources/tencent
Network rate is limited to one request per second for data AND images.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haikesi.data import Cancelled, DataError, DataStore, TencentClient, atomic_json, utc_now, validate_url


def image_bytes(data: bytes) -> bool:
    return data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff") or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")


def icon_urls(store: DataStore) -> set[str]:
    urls = {row["icon"] for row in [*store.heroes().values(), *store.augments().values()] if row.get("icon")}
    item_ids = set()
    for hid in store.heroes():
        for rows in store.hero_detail(hid).get("builds", {}).values():
            for row in rows:
                item_ids.update(row.get("items", []))
    items = store.items()
    urls.update(items[i]["icon"] for i in item_ids if i in items and items[i].get("icon"))
    return urls


def fetch_icons(store, cancel, output):
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output.parent / "icon_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {"source": "腾讯101", "icons": {}}
    urls = sorted(icon_urls(store))
    failures = {}
    for index, url in enumerate(urls, 1):
        validate_url(url)
        if cancel.is_set():
            raise Cancelled()
        name = hashlib.sha256(url.encode("utf-8")).hexdigest() + ".img"
        dest = output / name
        old = manifest["icons"].get(url, {})
        if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == old.get("sha256"):
            continue
        try:
            content = store.client.fetch(url, cancel, max_bytes=8_000_000)
            if not image_bytes(content):
                raise DataError("腾讯图标响应不是支持的图片")
            if cancel.is_set():
                raise Cancelled()
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(content)
            os.replace(tmp, dest)
            manifest["icons"][url] = {"file": "icons/" + name, "sha256": hashlib.sha256(content).hexdigest(), "fetched_at": utc_now()}
            atomic_json(manifest_path, manifest)
        except (DataError, OSError) as exc:
            failures[url] = str(exc)
        if index % 25 == 0 or index == len(urls):
            print(f"icons {index}/{len(urls)} failures={len(failures)}", flush=True)
    return {"requested": len(urls), "available": sum(url in manifest["icons"] for url in urls), "errors": failures}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "resources" / "tencent")
    ap.add_argument("--no-icons", action="store_true")
    ap.add_argument("--icons-only", action="store_true")
    args = ap.parse_args()
    output = args.output.resolve()
    cancel = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: cancel.set())
    store = DataStore(output, output, client=TencentClient())
    result = {"complete": True}
    if not args.icons_only:
        def progress(event):
            if event["status"] in ("updated", "error", "complete", "paused"):
                print(f"{event['key']} {event['index']}/{event['total']} {event['status']} {event['message']}", flush=True)
        result = store.update(cancel, progress, include_icons=False)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    icon_result = None
    try:
        if not args.no_icons and not cancel.is_set():
            icon_result = fetch_icons(store, cancel, output / "icons")
    except Cancelled:
        result["cancelled"] = True
    resources = {}
    for p in output.glob("*.json"):
        if p.name.startswith("_") or p.name == "snapshot_manifest.json":
            continue
        resources[p.name] = {"sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "size": p.stat().st_size}
    hero_ids = sorted(store.heroes(), key=int)
    complete_heroes = [hid for hid in hero_ids if store.metadata("hero_" + hid)]
    report = {"source": "腾讯101", "built_at": utc_now(), "heroes": len(hero_ids), "hero_details": len(complete_heroes),
              "augments": len(store.augments()), "items": len(store.items()), "resources": resources, "icons": icon_result,
              "complete": bool(result.get("complete") and not result.get("cancelled") and len(complete_heroes) == len(hero_ids)
                               and (args.no_icons or icon_result and not icon_result["errors"]))}
    atomic_json(output / "snapshot_manifest.json", report)
    print(json.dumps({k:v for k,v in report.items() if k != "resources"}, ensure_ascii=False), flush=True)
    return 0 if report["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
