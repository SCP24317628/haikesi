"""Offline, pinned AramHex statistics used by the 2.9.9 research build.
The module never contacts the network. Data is imported by scripts/import_aramhex.py.
"""
from __future__ import annotations
import hashlib
import json
from functools import lru_cache
from .runtime import resources

SNAPSHOT_SHA256 = "9eca244fa40b270b7857055336f460cb3c22272b8334505a71e1723c641b03a0"

_SKILLS = {"3170": "Q", "3171": "W", "3172": "E", "3173": "R"}


@lru_cache(maxsize=1)
def _snapshot() -> dict:
    path = resources() / "aramhex" / "snapshot.json"
    try:
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != SNAPSHOT_SHA256:
            return {}
        data = json.loads(body)
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _row(raw):
    if not isinstance(raw, list) or len(raw) < 2:
        return None
    games, wins = raw[:2]
    if type(games) is not int or type(wins) is not int or games <= 0 or not 0 <= wins <= games:
        return None
    limit = metadata().get("low_sample_threshold", 3000)
    return {"games": games, "wins": wins, "losses": games - wins,
            "win_rate": wins / games, "low_sample": games < limit}


def metadata() -> dict:
    meta = _snapshot().get("meta", {})
    return dict(meta) if isinstance(meta, dict) else {}


def augment_stats(hero_id, augment_id) -> dict | None:
    raw = _snapshot().get("stats", {}).get(str(hero_id), {}).get(str(augment_id))
    out = _row(raw)
    if out is not None:
        out.update({"source": "AramHex", "source_url": metadata().get("source_url", "")})
    return out


def hero_augments(hero_id) -> dict[str, dict]:
    rows = _snapshot().get("stats", {}).get(str(hero_id), {})
    return {aid: row for aid in rows if (row := augment_stats(hero_id, aid)) is not None}


def pentakill_stats(hero_id) -> dict[str, dict]:
    result = {}
    names = _snapshot().get("names", {})
    for aid, key in _SKILLS.items():
        row = augment_stats(hero_id, aid)
        if row:
            result[key] = dict(row, augment_id=aid, name=names.get(aid, key))
    return result


def destiny_items(hero_id) -> list[dict]:
    rows = _snapshot().get("builds", {}).get(str(hero_id), [])
    output = []
    pooled_heroes = set(metadata().get("pooled", {}).get("heroes", []))
    pooled = str(hero_id) in pooled_heroes
    for raw in rows:
        if not isinstance(raw, list) or len(raw) < 5:
            continue
        games, wins, item, name, style = raw[:5]
        row = _row([games, wins])
        if not row:
            continue
        row.update({"item": str(item), "name": str(name), "style": str(style or ""),
                    "pooled": pooled, "augment_id": "3081",
                    "source": "AramHex", "source_url": metadata().get("source_url", "")})
        output.append(row)
    return output


def augment_name(augment_id) -> str:
    return _snapshot().get("names", {}).get(str(augment_id), "")


def clear_cache():
    _snapshot.cache_clear()
