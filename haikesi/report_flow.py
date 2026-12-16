"""An F6 press may carry one unfulfilled request through the same game's loading screen."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from . import draft_chat
from .game import GameState, _room_id, report_size_ok


def match_key(state):
    return state.game_root, state.queue_id, state.game_id, state.custom_game


def _consistent(previous, current):
    """Do not carry an identity across a substitution. Swapping champions is OK."""
    if not previous or not current:
        return True
    if len(previous) != len(current):
        return False
    for name in ("puuid", "summoner_id"):
        old = {getattr(s, name) for s in previous if getattr(s, name)}
        new = {getattr(s, name) for s in current if getattr(s, name)}
        if len(old | new) > len(current):
            return False
    return True


@dataclass(repr=False)
class DraftIntent:
    origin: GameState
    limit: int
    pressed_at: float
    wait_until: float = field(init=False)
    failed: bool = False
    request: GameState | None = None
    entered_at: float | None = None
    locked_room: str = ""
    seats: tuple = ()

    def __post_init__(self):
        self.wait_until = self.pressed_at + 6
        self.locked_room = self.origin.draft_room
        roster = self.origin.draft_seats or self.origin.match_seats
        self.seats = roster if report_size_ok(self.origin, len(roster)) else ()

    def _can_bind_game_id(self, state, now):
        """A late real ID can complete a waiting draft, never authorize a second send."""
        old = self.origin
        if (self.failed or self.request is not None or self.entered_at is not None
                or not self.pressed_at <= now < self.wait_until
                or not draft_chat.selecting(old) or not draft_chat.selecting(state)
                or not old.game_root or state.game_root != old.game_root
                or state.queue_id != old.queue_id or state.custom_game is not old.custom_game
                or not self.locked_room or _room_id(self.locked_room) != self.locked_room
                or old.draft_room != self.locked_room or state.draft_room != self.locked_room
                or not isinstance(old.game_id, str) or not re.fullmatch(r"local-[1-9][0-9]*", old.game_id)
                or not isinstance(state.game_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", state.game_id)):
            return False

        # A snapshot may have no seats yet. Keep waiting in the same room, but
        # never replace a previously observed participant on the ID boundary.
        previous = self.seats or old.draft_seats or old.match_seats
        current = state.draft_seats or state.match_seats
        if current and not report_size_ok(state, len(current)):
            return False
        if not previous:
            return True
        players = {s.cell: (s.puuid, s.summoner_id) for s in previous}
        return (len(players) == len(previous) == len(current)
                and {s.cell for s in current} == players.keys()
                and all((s.puuid or s.summoner_id) and players[s.cell] == (s.puuid, s.summoner_id)
                        for s in current))

    def observe(self, state, now):
        """A lobby, dodge, other room or disconnect revokes consent. Never persist it."""
        if not state.connected or not state.is_hex or not state.game_id or now - self.pressed_at > 300:
            return False
        if match_key(state) != match_key(self.origin):
            if not self._can_bind_game_id(state, now):
                return False
            self.origin = state
        if draft_chat.selecting(state):
            if self.entered_at is not None or (self.locked_room and state.draft_room
                                              and self.locked_room != state.draft_room):
                return False
            self.locked_room = self.locked_room or state.draft_room
            roster = state.draft_seats or state.match_seats
        elif state.in_game and state.phase in ("GameStart", "InProgress"):
            # Never guess a handoff from synthetic local IDs or a new game.
            if not state.game_id.isdecimal() or not report_size_ok(state, len(self.seats)):
                return False
            if state.phase == "InProgress" and self.entered_at is None:
                self.entered_at = now
            if self.entered_at is not None and (now - self.entered_at > 150 or state.phase != "InProgress"):
                return False
            if self.request is None:
                self.failed = True
            roster = state.match_seats
        else:
            return False
        if roster and report_size_ok(state, len(roster)):
            if not _consistent(self.seats, roster):
                return False
            self.seats = self.seats or roster
        return True

    def may_submit(self, state, now):
        return (self.failed and self.request is None and self.entered_at is not None
                and self.observe(state, now) and state.phase == "InProgress")
