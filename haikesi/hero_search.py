"""Search the same local hero names and player terms in both hero pickers."""
from __future__ import annotations

import unicodedata

from .hero_aliases import HERO_ALIASES


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ü", "v")
    return "".join(char for char in text if char.isalnum())


def _terms(hid, hero):
    names = (hero.get("name"), hero.get("nick"), hero.get("alias"),
             *(hero.get("keywords") or "").split(","), *HERO_ALIASES.get(hid, ()))
    return frozenset(filter(None, (normalize(s) for s in names if s)))


class HeroSearch:
    """Precompute search terms once per dictionary revision. Preserve caller order on ties."""
    def __init__(self, heroes, *, order=None):
        self.terms = {hid: _terms(hid, hero) for hid, hero in heroes.items()}
        self.ids = sorted(heroes, key=order or (lambda hid: heroes[hid]["name"]))

    def find(self, text):
        if not text.strip():
            return self.ids
        query = normalize(text)
        if not query:
            return []
        exact, prefix, partial = [], [], []
        for hid in self.ids:
            terms = self.terms[hid]
            if query in terms:
                exact.append(hid)
            elif any(term.startswith(query) for term in terms):
                prefix.append(hid)
            elif any(query in term for term in terms):
                partial.append(hid)
        # Short initials such as EZ otherwise also match the middle of unrelated pinyin.
        if len(query) == 2 and query.isascii() and exact:
            return exact
        return exact + prefix + partial
