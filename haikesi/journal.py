"""Private, bounded match history. No account or game identifiers on disk."""
import json
import re
import time
from collections import Counter

from .data import atomic_json
from .strategy import PREFERENCES


def _id(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value)


def _ids(values):
    return [v for v in values if _id(v)][:12] if isinstance(values, list) else []


def load_json(path):
    try:
        if path.stat().st_size <= 1_000_000:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (ValueError, OSError, RecursionError):
        pass
    return {}


def record(hero, picks, items, result, at):
    return {"hero": hero, "picks": list(dict.fromkeys(_ids(picks))),
            "items": _ids(items), "result": result if result in ("win", "loss") else "",
            "at": at if type(at) is int and 0 < at < 4_000_000_000 else 0}


def stats(history, key):
    counts, known, wins = Counter(), Counter(), Counter()
    for game in history:
        for entry in ([game["hero"]] if key == "hero" else game["picks"]):
            counts[entry] += 1
            if game["result"]:
                known[entry] += 1
                wins[entry] += game["result"] == "win"
    return {entry: (n, wins[entry], known[entry]) for entry, n in counts.most_common()}


class Journal:
    def __init__(self, directory):
        self.path = directory / "journal.json"
        data = load_json(self.path)
        prefs, history = data.get("preferences"), data.get("history")
        self.preferences = {k: v for k, v in prefs.items() if _id(k) and isinstance(v, str)
                            and v and v in PREFERENCES} if isinstance(prefs, dict) else {}
        self.history = [record(g["hero"], g.get("picks"), g.get("items"), g.get("result"), g.get("at"))
                        for g in history[:300] if isinstance(g, dict) and _id(g.get("hero"))] if isinstance(history, list) else []
        self.clear_current()
        self.dirty = False

    def clear_current(self):
        self.key = self.hero = None
        self.picks, self.automatic, self.last_choices, self.items = [], [], [], []
        self.result = ""
        self.played = False

    def save(self):
        try:
            atomic_json(self.path, {"preferences": self.preferences, "history": self.history})
            self.dirty = False
        except OSError:
            self.dirty = True

    def finish(self, enabled):
        if enabled and self.played and _id(self.hero):
            self.history.insert(0, record(self.hero, self.picks, self.items, self.result, int(time.time())))
            del self.history[300:]
            self.save()
        self.clear_current()

    def enter(self, key, hero, playing, enabled):
        if self.key != key:
            self.finish(enabled)
        elif self.hero != hero:
            self.clear_current()
        self.key, self.hero = key, hero
        self.played |= playing

    def live(self, data):
        if not self.key:
            return
        if data.get("result") in ("win", "loss"):
            self.result = data["result"]
        if data.get("items") or data.get("gold") is not None:
            self.items = _ids(data.get("items"))
        chosen = _ids(data.get("augments"))
        if chosen:
            manual = [k for k in self.picks if k not in self.automatic]
            self.automatic = chosen
            self.picks = list(dict.fromkeys(chosen + manual))[:12]

    def change(self, aid, remove=False):
        if not self.key or not _id(aid):
            return
        if remove and aid in self.picks and aid not in self.automatic:
            self.picks.remove(aid)
        if not remove and aid not in self.picks and len(self.picks) < 12:
            self.picks.append(aid)
