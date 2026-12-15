"""Build resources/spell_names.json from Tencent's public champion pages.

Run python scripts/update_spell_names.py when preparing a release. The game
assistant never needs to fetch these pages. Only a complete lookup replaces
the previous one. Each page carries its own version, separate from hero_list.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from haikesi.data import DataError, GTIMG, TencentClient, atomic_json, parse_heroes

ROSTER = ROOT / "resources/tencent/heroes.json"
OUTPUT = ROOT / "resources/spell_names.json"
KEYS = "QWER"

# Some Tencent pages retain pre-rework entries. Only resolve the exact known
# conflicts, never silently prefer the first/last row for a new collision.
# https://lol.qq.com/gicp/news/410/37079862.html (Shyvana rework)
# https://lol.qq.com/gicp/news/410/37101296.html (Mel Q now refunds cooldown
# on champion hit and costs 60-80, identifying the 耀光弹幕 row in 800.js).
REWORKS = {
    ("102", "Q"): ("龙牙突刺", "焚焰打击"),
    ("102", "W"): ("烈火燎原", "烈火圣盾"),
    ("102", "E"): ("烈焰吐息", "爆炎吐息"),
    ("800", "Q"): ("耀光齐射", "耀光弹幕"),
}


def spell_names(page: dict, hero: dict) -> dict[str, str]:
    """Use spellKey, never the order of the rows (typically E, passive, Q, R, W)."""
    info = page.get("hero") if isinstance(page, dict) else None
    if (not isinstance(info, dict) or str(info.get("heroId")) != hero["id"]
            or info.get("alias") != hero["alias"]):
        raise ValueError("英雄 ID 或别名不匹配")
    if not isinstance(page.get("spells"), list):
        raise ValueError("缺少技能列表")

    candidates = {key: set() for key in KEYS}
    for row in page["spells"]:
        if not isinstance(row, dict) or str(row.get("heroId")) != hero["id"]:
            raise ValueError("技能所属英雄不匹配")
        key = str(row.get("spellKey", "")).upper()
        if key == "PASSIVE":
            continue
        if key not in candidates:
            raise ValueError(f"技能键无效 {key!r}")
        name = row.get("name")
        if (not isinstance(name, str) or not name.isprintable() or len(name) > 40
                or not re.search(r"[\u4e00-\u9fff]", name)
                or re.search(r"[<>{}@_�]|未知技能|暂无|未命名", name)):
            raise ValueError(f"{key} 技能名无效 {str(name)[:60]!r}")
        # Retain both names for transforming champions, including the separator.
        candidates[key].add(" ".join(name.split()))
    names = {}
    for key, options in candidates.items():
        rework = REWORKS.get((hero["id"], key))
        if rework and options == set(rework):
            names[key] = rework[1]
        elif len(options) == 1 and not (rework and rework[0] in options):
            names[key] = next(iter(options))
        else:
            raise ValueError(f"{key} 技能名缺失、冲突或过期 {sorted(options)}")
    if len(set(names.values())) != len(KEYS):
        raise ValueError(f"技能缺失或重名 {names}")
    return names


def main() -> int:
    roster = json.loads(ROSTER.read_text(encoding="utf-8"))
    heroes = parse_heroes(roster["raw"])
    if heroes != roster["data"]:
        raise ValueError("英雄列表与原始快照不匹配")

    client = TencentClient(interval=0.12, timeout=8, retries=2)
    cancel = threading.Event()
    names = {}
    versions = Counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            jobs = {pool.submit(client.json, f"{GTIMG}/js/hero/{hid}.js", cancel): hid
                    for hid in heroes}
            for job in as_completed(jobs):
                hid = jobs[job]
                try:
                    page = job.result()
                except DataError as exc:
                    print(f"{hid} {heroes[hid]['name']} {exc}", file=sys.stderr)
                    return 1
                try:
                    names[hid] = spell_names(page, heroes[hid])
                    versions[str(page.get("version"))] += 1
                except ValueError as exc:
                    print(f"{hid} {heroes[hid]['name']} {exc}", file=sys.stderr)
        finally:
            cancel.set()

    if len(names) != len(heroes):
        print(f"Validated {len(names)}/{len(heroes)} heroes. No files written.", file=sys.stderr)
        return 1
    print(f"{len(names)} heroes, {len(names) * len(KEYS)} spells. "
          f"Roster {roster['metadata'].get('patch')}, spell pages {dict(sorted(versions.items()))}.")
    atomic_json(OUTPUT, {hid: names[hid] for hid in sorted(heroes, key=int)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
