"""In-memory evidence for the four normal Mayhem offers, independent of held cards."""
from __future__ import annotations

from bisect import bisect_right
from math import isfinite

from .tab_data import offer_quality, quality_of


_LEVELS = (1, 7, 11, 15)


def _resolved(old, new):
    # Companion.observe upgrades a provisional key in place when the client
    # supplies its real game ID. Never transfer between heroes or installs.
    if old is None or old[1] != new[1]:
        return False
    prior, current = old[0], new[0]
    return (isinstance(prior, tuple) and isinstance(current, tuple)
            and len(prior) == len(current) == 2 and prior[0] == current[0]
            and str(prior[1]).startswith("local-") and str(current[1]).isdecimal())


class RoundTracker:
    """Consume the active journal and fresh, validated Live Client / OCR events.

    A stage is an eligibility window, never a grant. Each window can contribute
    one quality from a stable offer. Only the opening grant can be reconstructed
    from a held card, and that evidence must remain retractable.
    """

    def __init__(self, store):
        self.store = store
        self.reset()

    def reset(self):
        self._match = None
        self.picks = ()
        self._types = {}
        self._stage = self._last_stage = 0
        self._deaths = self._dead = None
        self._death_stage = 0
        self._issued = {}
        self._grant = None
        self._opening_offer = False
        self._uncertain = 0
        self._groups = set()
        self._last_at = 0.
        self._observation = 0
        self._overlevel = False
        self.hide()

    def hide(self):
        """A hidden or revoked card breaks a read pair, never a confirmed round."""
        self._pending = None

    @property
    def qualities(self) -> tuple[str, ...] | None:
        path = dict(self._issued)
        if self._grant:
            path[1] = self._types[self._grant]
        # Superfans grants an extra augment at 21. A missed regular deal
        # cannot be recovered from bonus cards, even if they all match.
        if self._overlevel and len(path) < len(_LEVELS):
            return None
        # A late start or missed window cannot be filled by counting inventory.
        if not path:
            return () if self._last_stage == 1 and not self._uncertain else None
        if (max(path) != len(path) or self._last_stage > len(path) + 1
                or self._death_stage > len(path) or self._uncertain > len(path)):
            return None
        return tuple(path[i] for i in range(1, len(path) + 1))

    def sync(self, key, hero, picks, live):
        """Call with j.key, j.hero, j.picks and companion.context(hero)[0]."""
        if not key or not hero:
            self.reset()
            return
        match = key, str(hero)
        if match != self._match:
            if _resolved(self._match, match):
                self.hide()
            else:
                self.reset()
            self._match = match
        # j.picks merges the validated selection field with manual corrections.
        # Never read last_choices, offered IDs, inferred Destiny or item slots.
        held = tuple(dict.fromkeys(str(aid) for aid in picks or ()))
        for aid in held:
            if aid not in self._types:
                self._types[aid] = quality_of(self.store, aid)
        self.picks = tuple(aid for aid in held if self._types[aid])
        if self._grant not in self.picks:
            self._grant = None

        live = live or {}
        level, seconds = live.get("level"), live.get("game_time")
        if type(level) is int and 18 < level <= 21:
            # HEARTSTEEL can also raise the cap. Don't infer which band played.
            # Keep accepting held IDs above, but never re-open a regular window
            # on reconnect or on an older, lower-level snapshot.
            self._overlevel = True
            self.hide()
        if self._overlevel:
            self._stage = 0
            return
        if type(level) is int and 1 <= level <= 18:
            stage = bisect_right(_LEVELS, level)
        elif level is None and type(seconds) in (int, float) and 0 <= seconds <= 60:
            stage = 1
        else:
            stage = 0
        # A missing / out-of-order snapshot is not a new match. Retain only
        # confirmed facts, and wait for a current level before counting offers.
        if stage < self._last_stage:
            stage = 0
        if stage != self._stage:
            self.hide()
        self._stage = stage
        if not stage:
            return
        self._last_stage = stage
        deaths, dead = live.get("deaths"), live.get("is_dead")
        if type(deaths) is int and deaths >= 0:
            if self._deaths is not None and deaths > self._deaths:
                self._death_stage = stage
            self._deaths = max(self._deaths or 0, deaths)
        if type(dead) is bool:
            if dead and not self._dead:
                self._death_stage = stage
            self._dead = dead

        # A selection made after a visible offer can be upgraded or transformed.
        # In that case only a stable observation of the original deal counts.
        if stage == 1 and not self._opening_offer and len(self.picks) == len(held) == 1:
            self._grant = self.picks[0]

    def offer(self, key, hero, offer, revoked=()):
        """Accept only the current session's independent, full OCR observations."""
        if self._match != (key, str(hero)) or not self._stage:
            return
        if (not offer or offer.group_changed or any(offer.pending_columns)
                or any(offer.timed_out) or any(revoked or ())):
            self.hide()
            return
        if offer.source == "cache":
            return
        at = offer.at
        if type(at) not in (int, float) or not isfinite(at) or at <= self._last_at:
            return
        if offer.observation and offer.observation <= self._observation:
            return
        # The detector refreshes unchanged titles on a five-second cycle.
        if at - self._last_at > 7:
            self.hide()
        self._last_at, self._observation = at, offer.observation
        ids = tuple(offer.slots)
        stage = self._stage
        if stage == 1 and not self._opening_offer and not self._grant:
            # One read isn't enough to establish a quality. It does distinguish
            # a selection from an automatic grant, including a mixed upgrade.
            for aid in ids:
                if aid and aid not in self._types:
                    self._types[aid] = quality_of(self.store, aid)
            self._opening_offer = any(self._types.get(aid) for aid in ids)
        if self._pending != ids:
            self._pending = ids
            return
        group = frozenset(ids)
        if stage in self._issued or (stage == 1 and self._grant):
            if len(group) in (3, 4) and None not in group:
                self._groups.add(group)
            return
        quality = offer_quality(self.store, ids)
        if not quality:
            if len(group) == len(ids) in (3, 4) and all(quality_of(self.store, aid) for aid in ids):
                self._uncertain = stage
            return
        if stage > 1:
            # Reopening a prior group, or a late single-column reroll, is
            # insufficient even after a level change. If deaths are exposed,
            # also require a qualifying death in the new eligibility window.
            if (any(len(group - previous) < 2 for previous in self._groups)
                    or ((self._dead is not None or self._deaths is not None)
                        and self._death_stage != stage)):
                return
        self._issued[stage] = quality
        self._groups.add(group)
