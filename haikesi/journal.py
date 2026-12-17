"""Keep the current selection in memory and persist augment preferences only."""
import json
import re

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


class Journal:
    def __init__(self, directory):
        self.path = directory / "augment-preferences.json"
        # Read legacy favorites until the first preference change. Leave the
        # original file intact, including any matches recorded by older builds.
        source = self.path if self.path.exists() else directory / "journal.json"
        prefs = load_json(source).get("preferences")
        self.preferences = {k: v for k, v in prefs.items() if _id(k) and isinstance(v, str)
                            and v and v in PREFERENCES} if isinstance(prefs, dict) else {}
        self.clear_current()
        self.dirty = False

    def clear_current(self):
        self.key = self.hero = None
        self.picks, self.automatic, self.last_choices = [], [], []

    def enter(self, key, hero):
        if (key, hero) != (self.key, self.hero):
            self.clear_current()
            self.key, self.hero = key, hero

    def save(self):
        try:
            atomic_json(self.path, {"preferences": self.preferences})
            self.dirty = False
        except OSError:
            self.dirty = True

    def live(self, data):
        if not self.key:
            return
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
