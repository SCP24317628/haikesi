"""Read a single official, local Live Client snapshot without retaining identities."""
from __future__ import annotations

import json
import math
import warnings

import requests
from urllib3.exceptions import InsecureRequestWarning


_URL = "https://127.0.0.1:2999/liveclientdata/allgamedata"
_LIMIT = 2 * 1024 * 1024


def _empty():
    return {"gold": None, "items": [], "enemies": [], "augments": [], "result": ""}


def _snapshot():
    # One GET keeps the active player, inventory and end event in the same game.
    with requests.Session() as session, warnings.catch_warnings():
        session.trust_env = False
        warnings.simplefilter("ignore", InsecureRequestWarning)
        with session.get(_URL, verify=False, timeout=(.25, .5), allow_redirects=False,
                         stream=True) as response:
            if response.status_code != 200:
                return None
            content = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if len(content) + len(chunk) > _LIMIT:
                    return None
                content.extend(chunk)
            return json.loads(content)


def _id(value):
    value = str(value)
    return value if value.isascii() and value.isdecimal() and 1 <= len(value) <= 9 and value[0] != "0" else ""


def _champion(row, heroes):
    hid = _id(row.get("championId"))
    raw = row.get("rawChampionName")
    prefix = "game_character_displayname_"
    if isinstance(raw, str) and raw.lower().startswith(prefix):
        alias = raw[len(prefix):].casefold()
        ids = [k for k, h in heroes.items() if alias and str(h.get("alias", "")).casefold() == alias]
    elif hid in heroes:
        ids = [hid]
    else:
        label = row.get("championName")
        ids = [k for k, h in heroes.items() if label and label in (h.get("name"), h.get("alias"))]
    if len(ids) == 1 and (not hid or hid == ids[0]):
        return ids[0]
    return None


def _local(active, players):
    # A display name alone can be shared by multiple accounts. Prefer a full
    # Riot ID, never a champion-only or partial player-name match.
    for key in ("riotId", "summonerName"):
        label = active.get(key)
        if not isinstance(label, str) or not label.strip():
            continue
        matches = [r for r in players if label == r.get(key)]
        if len(matches) == 1:
            row = matches[0]
            if key == "summonerName" and active.get("riotId") and row.get("riotId") not in (None, "", active["riotId"]):
                return None
            return row
        if matches or key == "riotId" and any(r.get(key) for r in players):
            return None
    return None


def _chosen(active, local, store):
    # Most Live Client versions expose no selected augment field. Items, runes,
    # candidate lists and generic events must never be interpreted as picks.
    chosen = None
    for row in (active, local):
        for field in ("selectedAugmentIds", "selectedAugments"):
            if field not in row:
                continue
            entries = row[field]
            if not isinstance(entries, list) or len(entries) > 12:
                return []
            ids = [_id(a.get("augmentID", a.get("augmentId"))) if isinstance(a, dict) else _id(a)
                   for a in entries]
            if len(set(ids)) != len(ids) or (chosen is not None and set(chosen) != set(ids)):
                return []
            chosen = ids
    if chosen and set(chosen) <= store.augments().keys():
        return chosen
    return []


def _outcome(events):
    rows = events.get("Events") if isinstance(events, dict) else None
    if not isinstance(rows, list):
        return ""
    ends = [r.get("Result") for r in rows if isinstance(r, dict) and r.get("EventName") == "GameEnd"]
    if len(ends) == 1 and isinstance(ends[0], str):
        return {"win": "win", "lose": "loss", "loss": "loss"}.get(ends[0].lower(), "")
    return ""


def parse_live(data, hero_id, store):
    if not isinstance(data, dict):
        return _empty()
    active, players = data.get("activePlayer"), data.get("allPlayers")
    if (not isinstance(active, dict) or not isinstance(players, list) or not 1 <= len(players) <= 20
            or not all(isinstance(row, dict) for row in players)):
        return _empty()
    heroes = store.heroes()
    local = _local(active, players)
    if not local or str(hero_id) not in heroes or _champion(local, heroes) != str(hero_id):
        return _empty()
    team = local.get("team")
    if team not in ("ORDER", "CHAOS"):
        return _empty()
    opposite = "CHAOS" if team == "ORDER" else "ORDER"
    enemies = [hid for row in players if row.get("team") == opposite and (hid := _champion(row, heroes))]
    result = _empty()
    result.update(enemies=enemies, result=_outcome(data.get("events")), augments=_chosen(active, local, store))
    inventory = local.get("items")
    if not isinstance(inventory, list) or len(inventory) > 16:
        return result
    items = []
    for entry in inventory:
        if not isinstance(entry, dict) or not (iid := _id(entry.get("itemID"))):
            return result
        items.append(iid)  # Each slot counts once, even for a stack of potions.
    gold = active.get("currentGold")
    result["items"] = items
    if type(gold) in (float, int) and 0 <= gold <= 1_000_000 and math.isfinite(gold):
        result["gold"] = float(gold)
    return result


class LiveReader:
    def __init__(self, store):
        self.store = store

    def read(self, hero_id):
        if not _id(hero_id):
            return _empty()
        try:
            return parse_live(_snapshot(), hero_id, self.store)
        except (requests.RequestException, OSError, ValueError, TypeError, RecursionError, OverflowError):
            return _empty()
