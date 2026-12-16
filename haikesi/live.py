"""Read a single official, local Live Client snapshot without retaining identities."""
from __future__ import annotations

import json
import math
import re
import warnings

import requests
from urllib3.exceptions import InsecureRequestWarning


_URL = "https://127.0.0.1:2999/liveclientdata/allgamedata"
_LIMIT = 2 * 1024 * 1024
_RAW_CHAMPION = re.compile(r"(?:game_character_displayname_([a-z0-9]+)|character_([a-z0-9]+)_name)",
                           re.IGNORECASE | re.ASCII)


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


def live_champion(row, heroes, *, require_raw=False):
    """Match both Live Client key formats against an exact, unique game alias."""
    hid = _id(row.get("championId"))
    raw = row.get("rawChampionName")
    key = _RAW_CHAMPION.fullmatch(raw) if isinstance(raw, str) else None
    if key:
        alias = (key[1] or key[2]).casefold()
        ids = [k for k, h in heroes.items() if str(h.get("alias", "")).casefold() == alias]
    elif require_raw or (isinstance(raw, str) and raw.lower().startswith(
            ("game_character_displayname_", "character_"))):
        return None
    elif hid in heroes:
        ids = [hid]
    else:
        label = row.get("championName")
        # On zh_CN championName can be the official title (星籁歌姬), not the name.
        ids = [k for k, h in heroes.items() if label and label in (h.get("name"), h.get("nick"), h.get("alias"))]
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


def _team_context(result, players, local, heroes, store):
    """Keep the order of recognized champions and their visible item slots paired."""
    team = local["team"]
    opposite = "CHAOS" if team == "ORDER" else "ORDER"
    sides = {team: ("allies", "ally_items"), opposite: ("enemies", "enemy_items")}
    groups = {"ally_items": [], "enemy_items": []}
    # An empty list means a verified solo team. A failed snapshot has no such key.
    if any(row.get("team") not in (team, opposite, "NEUTRAL") for row in players):
        result["unresolved_team"] = True
    known = None
    for row in players:
        side = row.get("team")
        if row is local or side not in (team, opposite):
            continue
        hid = live_champion(row, heroes)
        if not hid:
            if side == team:
                result["unresolved_team"] = True
            else:
                result["unresolved_opponents"] = True
            continue
        roster, inventory = sides[side]
        result.setdefault(roster, []).append(hid)
        slots = row.get("items")
        items = []
        if isinstance(slots, list) and 0 < len(slots) <= 16:
            if known is None:
                known = store.items().keys()
            items = [iid for slot in slots if isinstance(slot, dict)
                     and (iid := _id(slot.get("itemID"))) in known]
        groups[inventory].append(items)
    if not result.get("unresolved_team"):
        result.setdefault("allies", [])
    for key, inventories in groups.items():
        if any(inventories):
            result[key] = inventories


def parse_live(data, hero_id, store):
    if not isinstance(data, dict):
        return _empty()
    active, players = data.get("activePlayer"), data.get("allPlayers")
    if (not isinstance(active, dict) or not isinstance(players, list) or not 1 <= len(players) <= 20
            or not all(isinstance(row, dict) for row in players)):
        return _empty()
    heroes = store.heroes()
    local = _local(active, players)
    if not local or str(hero_id) not in heroes or live_champion(local, heroes) != str(hero_id):
        return _empty()
    team = local.get("team")
    if team not in ("ORDER", "CHAOS"):
        return _empty()
    result = _empty()
    result.update(result=_outcome(data.get("events")), augments=_chosen(active, local, store))
    if any(key in player for player in (active, local) for key in ("selectedAugments", "selectedAugmentIds")):
        # Even an empty or inconsistent explicit list takes precedence over a UI inference.
        result["selection_field"] = True
    _team_context(result, players, local, heroes, store)
    for level in (active.get("level"), local.get("level")):
        # Special openers can raise the cap, including a bonus at level 21.
        if type(level) is int and 1 <= level <= 21:
            result["level"] = level
            break
    scores = local.get("scores")
    deaths = scores.get("deaths") if isinstance(scores, dict) else None
    if type(deaths) is int and 0 <= deaths <= 1000:
        result["deaths"] = deaths
    if type(local.get("isDead")) is bool:
        result["is_dead"] = local["isDead"]
    game = data.get("gameData")
    seconds = game.get("gameTime") if isinstance(game, dict) else None
    if (type(seconds) is int or type(seconds) is float and math.isfinite(seconds)) and seconds >= 0:
        result["game_time"] = int(seconds)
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
