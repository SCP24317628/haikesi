"""A late game ID must never move an F6 request to a different draft."""
from dataclasses import replace
from pathlib import Path

import pytest

from haikesi import draft_chat
from haikesi.game import DraftSeat, GameState
from haikesi.report_flow import DraftIntent


def selection(**changes):
    state = GameState(connected=True, phase="ChampSelect", is_hex=True, game_id="local-7",
                      game_root=Path("mock-client"), queue_id=2400, draft_room="room@draft.test")
    return replace(state, **changes)


def team(size=5):
    return tuple(DraftSeat(i, str(i + 10), f"dummy-{i}", str(100 + i)) for i in range(size))


def real(state, **changes):
    return replace(state, **dict({"game_id": "1234567890123"}, **changes))


@pytest.mark.parametrize("queue,size", [(2400, 5), (2410, 5), (3270, 1), (3270, 4)])
def test_waiting_in_one_room_accepts_first_complete_roster_and_one_real_id(queue, size):
    start = selection(queue_id=queue, custom_game=queue == 3270)
    intent = DraftIntent(start, 20, 10.)
    assert not draft_chat.ready(start)
    bound = real(start, draft_seats=team(size))
    assert intent.observe(bound, 10.4)
    assert draft_chat.ready(bound) and intent.origin.game_id == bound.game_id
    assert start.game_id == "local-7" and intent.seats == bound.draft_seats
    assert (intent.pressed_at, intent.wait_until, intent.limit) == (10., 16., 20)
    assert not intent.failed and intent.request is None and not intent.may_submit(bound, 10.6)
    assert intent.observe(replace(bound), 10.8)
    for other_id in ("local-7", "local-8", "555555"):
        assert not intent.observe(replace(bound, game_id=other_id), 11.)
        assert intent.origin.game_id == bound.game_id


def test_room_can_stay_unready_but_is_not_permission_for_an_opening_send():
    start = selection()
    intent = DraftIntent(start, 50, 10.)
    assert intent.observe(real(start), 11.)
    assert not intent.seats and intent.wait_until == 16.
    game = real(start, phase="InProgress", in_game=True, match_seats=team(), draft_room="")
    assert not intent.observe(game, 12.)
    assert not intent.may_submit(game, 12.)


def test_real_id_before_roster_does_not_reset_the_wait():
    start = selection()
    intent = DraftIntent(start, 50, 10.)
    assert intent.observe(real(start), 11.)
    assert intent.observe(real(start, draft_seats=team()), 12.)
    assert intent.seats == team() and intent.wait_until == 16.


@pytest.mark.parametrize("change", [
    dict(connected=False), dict(is_hex=False), dict(in_game=True), dict(phase="Lobby"),
    dict(phase="GameStart", in_game=True), dict(phase="InProgress", in_game=True),
    dict(game_root=None), dict(game_root=Path("other-client")), dict(queue_id=2410),
    dict(queue_id=None), dict(custom_game=True), dict(draft_room=""),
    dict(draft_room="room@other.test"), dict(draft_room="other"), dict(draft_seats=team(4)),
])
def test_reject_unconfirmed_or_changed_context(change):
    start = selection()
    intent = DraftIntent(start, 50, 10.)
    assert not intent.observe(real(start, **change), 11.)
    assert intent.origin is start and intent.entered_at is None and not intent.seats


@pytest.mark.parametrize("change", [
    dict(connected=False), dict(phase="Lobby"), dict(phase="InProgress", in_game=True),
    dict(game_root=None), dict(draft_room=""), dict(draft_room="0"), dict(draft_room=" "),
    dict(queue_id=0), dict(is_hex=False),
])
def test_requires_a_verified_original_selection(change):
    start = selection(**change)
    intent = DraftIntent(start, 50, 10.)
    assert not intent.observe(real(start), 11.)


@pytest.mark.parametrize("old_id", ["local-", "local-0", "local--7", "local-other", "", "12", "local-７"])
def test_malformed_or_existing_real_id_cannot_be_upgraded(old_id):
    start = selection(game_id=old_id)
    assert not DraftIntent(start, 50, 10.).observe(real(start), 11.)


@pytest.mark.parametrize("new_id", ["0", "001", "", "-1", "local-9", "123 ", "１２３", "1" * 21, 123])
def test_only_a_canonical_positive_numeric_id_can_be_bound(new_id):
    start = selection()
    assert not DraftIntent(start, 50, 10.).observe(real(start, game_id=new_id), 11.)


@pytest.mark.parametrize("pending,now", [
    ({"request": selection()}, 11.), ({"failed": True}, 11.), ({"entered_at": 10.5}, 11.),
    ({}, 16.), ({}, 17.), ({}, 9.9),
])
def test_never_rebind_an_attempt_or_expired_wait(pending, now):
    start = selection()
    intent = DraftIntent(start, 100, 10., **pending)
    assert not intent.observe(real(start, draft_seats=team()), now)
    assert intent.origin is start


def test_same_players_can_swap_champions_while_waiting():
    seats = team()
    start = selection(draft_seats=seats)
    swapped = (replace(seats[0], hero=seats[1].hero), replace(seats[1], hero=seats[0].hero), *seats[2:])
    assert DraftIntent(start, 50, 10.).observe(real(start, draft_seats=swapped), 11.)


@pytest.mark.parametrize("change", [
    dict(puuid="other"), dict(summoner_id="999"), dict(puuid="", summoner_id=""),
    dict(cell=2), dict(cell=8), None,
])
def test_known_roster_cannot_be_replaced_even_when_one_identifier_matches(change):
    seats = team()
    start = selection(match_seats=seats)
    intent = DraftIntent(start, 50, 10.)
    changed = () if change is None else (replace(seats[0], **change), *seats[1:])
    assert not intent.observe(real(start, match_seats=(), draft_seats=changed), 11.)
    assert intent.origin is start and intent.seats == seats


def test_resolving_a_synthetic_id_in_game_is_always_too_late():
    start = selection(draft_seats=team())
    for number in ("local-7", "123"):
        state = replace(start, in_game=True, phase="InProgress", game_id=number, match_seats=team())
        intent = DraftIntent(start, 50, 10.)
        assert not intent.observe(state, 11.)
        assert not intent.may_submit(state, 11.)
