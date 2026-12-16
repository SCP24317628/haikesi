"""Cold transition from champion select to the match. No desktop input or live client."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from haikesi import match_chat
from haikesi.app import HotkeyFilter
from haikesi.draft_chat import Result
from haikesi.game import GameState
from haikesi.vision import window as win
from test_draft_chat_ui import selection, ui


def solo():
    state = selection()
    return replace(state, custom_game=True, queue_id=3270, team_ids=state.team_ids[:1],
                   draft_seats=state.draft_seats[:1], match_seats=state.draft_seats[:1])


@pytest.fixture
def flow(ui, monkeypatch):
    c = ui.c
    monkeypatch.setattr(c.draft_notice, "present", Mock())
    monkeypatch.setattr(c.match_notice, "present", Mock())
    monkeypatch.setattr(c.match_notice, "isVisible", lambda: True)
    monkeypatch.setattr(win, "foreground_window", lambda: 123)
    monkeypatch.setattr(win, "client_rect", lambda _: win.Rect(0, 0, 1920, 1080))
    monkeypatch.setattr(match_chat, "game_target", lambda: (123,))
    monkeypatch.setattr(match_chat, "busy", lambda: False)
    monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda k: False))
    ui.job = Mock()
    ui.job.advance.return_value = match_chat.Outcome("模拟提交", True, "paste_attempted")
    ui.job.restore.return_value = True
    ui.submit = Mock(return_value=ui.job)
    ui.prepare = Mock(return_value=Result("", "模拟简报"))
    monkeypatch.setattr(match_chat, "submit", ui.submit)
    monkeypatch.setattr(match_chat, "prepare", ui.prepare)
    ui.worker.side_effect = None
    ui.worker.return_value = Result("选人失败")

    def enqueue(thread):
        if thread.name in ("champ-select-report", "match-report"):
            ui.pending.append(thread.run)
    monkeypatch.setattr("threading.Thread.start", enqueue)

    def enter(state=None, *, seconds=3):
        state = state or solo()
        monkeypatch.setattr(win, "find_game_window", lambda: 123)
        seats = state.match_seats or state.draft_seats
        loading = replace(state, phase="GameStart", in_game=True, draft_seats=(), draft_room="",
                          match_seats=seats)
        c.events.game.emit(loading)
        c.events.game.emit(replace(loading, phase="InProgress"))
        c.report_client = object()
        c.companion.live = dict(allies=[s.hero for s in seats if s.hero != state.hero_id], game_time=seconds)
        advance(0)

    def advance(seconds):
        ui.clock.return_value += seconds
        c.observed_at = c.companion.last_live = ui.clock()
        c.tick()

    ui.enter, ui.advance = enter, advance
    c.events.game.emit(solo())
    return ui


@pytest.mark.parametrize("state", [solo(), selection()])
def test_key_failure_transfers_only_one_attempt_after_full_warning(flow, state):
    u, c = flow, flow.c
    c.events.game.emit(state)
    assert c.report_key.poll_fallback and c.guide_timer.isActive()
    c.report_key.callback()
    c.report_key.callback()
    assert len(u.pending) == 1 and "核对" in c.draft_notice.present.call_args.args[0]
    u.pending.pop()()
    assert "补发" in c.draft_notice.present.call_args.args[0]
    u.enter(state)
    assert c.match_key.poll_fallback and len(u.pending) == 1
    u.pending.pop()()
    assert "3 秒" in c.match_notice.present.call_args.args[0]
    u.advance(2.99)
    assert not u.submit.called
    u.advance(.02)
    for _ in range(12):
        u.advance(1)
    u.submit.assert_called_once()
    assert u.submit.call_args.args[0].automatic and not u.pending


@pytest.mark.parametrize("case", ["none", "button", "success", "uncertain", "worker_error", "other_game",
                                  "other_team", "other_queue", "dodge", "disabled", "esc", "room", "late",
                                  "success_then_failure", "switch", "synthetic"])
def test_never_replay_uncertain_or_revoked_requests(flow, case, monkeypatch):
    u, c = flow, flow.c
    state = solo()
    if case == "synthetic":
        state = replace(state, game_id="local-2")
        c.events.game.emit(state)
    if case in ("success", "success_then_failure"):
        u.worker.return_value = Result("已发送", "成功")
    if case == "uncertain":
        u.worker.return_value = Result("不确定", uncertain=True)
    if case == "worker_error":
        u.worker.side_effect = RuntimeError("no details")
    if case != "none":
        if case == "button":
            c.companion.draft.report_button.click()
        else:
            c.report_key.callback()
        u.pending.pop()()
    if case == "success_then_failure":
        u.worker.return_value = Result("失败")
        u.advance(6)
        c.report_key.callback()
        u.pending.pop()()
    elif case == "other_game":
        state = replace(state, game_id="999")
    elif case == "other_team":
        state = replace(state, match_seats=(replace(state.match_seats[0], puuid="changed"),))
    elif case == "other_queue":
        state = selection()
    elif case == "dodge":
        c.events.game.emit(GameState(connected=True, phase="Lobby"))
    elif case == "room":
        c.events.game.emit(replace(state, draft_room="other"))
    elif case == "late":
        u.clock.return_value += 301
    elif case == "disabled":
        c.view.options["report_enabled"] = False
        c.apply_settings()
        c.view.options["report_enabled"] = True
        c.apply_settings()
    elif case == "esc":
        monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda k: k == 0x1B))
        c.poll_guide_keys()
    elif case == "switch":
        c.events.game.emit(replace(state, connected=False))
    u.enter(state)
    u.advance(4)
    assert not u.pending and not u.prepare.called and not u.submit.called


@pytest.mark.parametrize("result", [Result("失败"), Result("成功", "正文"), Result("未知", uncertain=True)])
def test_loading_before_draft_callback_waits_for_result(flow, result):
    u, c = flow, flow.c
    c.report_key.callback()
    draft_job = u.pending.pop()
    u.enter()
    assert not u.pending
    u.worker.return_value = result
    draft_job()
    u.advance(1)
    assert len(u.pending) == int(not result.text and not result.uncertain)


@pytest.mark.parametrize("action", ["esc", "shop", "choose", "typing", "background", "roster", "end",
                                    "unseen", "stale", "menu", "pause", "overlays", "disable", "late"])
def test_opening_cancel_is_final(flow, action, monkeypatch):
    u, c = flow, flow.c
    c.report_key.callback()
    u.pending.pop()()
    u.enter()
    u.pending.pop()()
    assert c.countdown
    if action == "esc":
        monkeypatch.setattr(match_chat, "busy", lambda: True)
        c.poll_guide_keys()
    elif action == "shop":
        c.last_shop_time = u.clock()
    elif action == "choose":
        c.last_offer_time = u.clock()
    elif action == "typing":
        c.chat_guard.editing = True
    elif action == "background":
        u.foreground.return_value = False
    elif action == "roster":
        c.companion.live["allies"] = ["234"]
    elif action == "end":
        c.companion.live["result"] = "win"
    elif action == "unseen":
        monkeypatch.setattr(c.match_notice, "isVisible", lambda: False)
    elif action == "stale":
        c.observed_state = replace(c.state, game_id="333")
    elif action == "menu":
        monkeypatch.setattr(c.detail, "isVisible", lambda: True)
    elif action == "pause":
        c.paused = True
    elif action == "overlays":
        c.overlays_hidden = True
    elif action == "late":
        c.companion.live["game_time"] = 65
    else:
        c.view.options["report_enabled"] = False
        c.apply_settings()
    u.advance(3.1)
    u.advance(12)
    assert not c.countdown and not u.pending and not u.submit.called


def test_unready_chat_f6_has_visible_response_and_carries_to_game(flow):
    u, c = flow, flow.c
    c.events.game.emit(replace(solo(), draft_room="", draft_seats=()))
    assert c.draft_registered
    c.report_key.callback()
    assert "等待" in c.draft_notice.present.call_args.args[0] and not u.pending
    u.enter()
    assert len(u.pending) == 1
    u.pending.pop()()
    u.advance(3.1)
    u.submit.assert_called_once()


def test_wait_for_actual_gameplay_and_never_mistake_missing_live_data_for_solo(flow):
    u, c = flow, flow.c
    c.report_key.callback()
    u.pending.pop()()
    u.enter(seconds=0)
    for data in ({}, {"game_time": 3}, {"allies": [], "game_time": 0},
                 {"game_time": 8, "allies": [], "unresolved_team": True}):
        c.companion.live = data
        u.advance(.5)
        assert not u.pending
    c.companion.live = {"game_time": 10, "allies": []}
    u.advance(.5)
    assert len(u.pending) == 1
