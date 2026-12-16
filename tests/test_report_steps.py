"""Qt report flow using simulated timers, team changes and input jobs only."""
from dataclasses import replace
from unittest.mock import Mock

import pytest

from haikesi import match_chat
from haikesi.draft_chat import Result
from test_match_chat import game, message, playing, store, ui
from test_report_flow import flow, solo


def start(u):
    c = u.c
    u.job.advance.side_effect = [230, 260, match_chat.Outcome("已尝试粘贴", True, "paste_attempted")]
    u.job.cancel.return_value = match_chat.Outcome("已停止输入", True, "send_cancelled")
    c.match_key.callback()
    u.pending.pop()()
    assert c.input_job is u.job and c.match_request is not None
    assert c.input_timer.isActive() and c.input_timer.interval() == 230
    assert c.input_timer.isSingleShot() and not u.job.restore.called
    c.match_key.callback()
    assert not u.pending
    c.input_timer.stop()
    c.input_timer.timeout.emit()
    assert c.input_timer.isActive() and c.input_timer.interval() == 260
    assert not u.job.restore.called and not u.job.cancel.called
    return c


def test_delayed_submit_restore_and_block_while_clipboard_locked(playing):
    u = playing
    c = start(u)
    u.job.restore.side_effect = [False, True]
    c.input_timer.stop()
    c.input_timer.timeout.emit()
    assert c.input_job is None and c.match_request is None
    assert c.match_cooldown == u.clock() + 10 and c.restore_job is u.job
    assert "已尝试" in c.match_notice.present.call_args.args[0]
    c.match_key.callback()
    assert not u.pending and "剪贴板" in c.match_notice.present.call_args.args[0]
    c.tick()
    assert c.restore_job is None and u.job.restore.call_count == 2
    c.input_timer.timeout.emit()
    assert u.job.advance.call_count == 3 and not u.job.cancel.called
    u.submit.assert_called_once()


@pytest.mark.parametrize("event", ["background", "escape", "disable", "team", "shop", "exit"])
def test_abort_mid_input_restores_once_and_ignores_queued_timer(playing, monkeypatch, event):
    u = playing
    c = start(u)
    if event == "background":
        u.foreground.return_value = False
        c.poll_guide_keys()
    elif event == "escape":
        monkeypatch.setattr(match_chat, "busy", lambda: True)
        c.poll_guide_keys()
    elif event == "disable":
        c.view.options["report_enabled"] = False
        c.apply_settings()
    elif event == "team":
        c.events.game.emit(replace(game(), match_seats=game().match_seats[::-1]))
    elif event == "shop":
        c.last_shop_time = u.clock()
        c.tick()
    else:
        c.shutdown()
    assert c.input_job is None and c.restore_job is None and c.match_request is None
    assert not c.input_timer.isActive() and c.match_cooldown == u.clock() + 10
    c.input_timer.timeout.emit()
    u.job.cancel.assert_called_once()
    u.job.restore.assert_called_once()
    assert u.job.advance.call_count == 2


def test_cancel_before_first_input_does_not_lock_hotkey(playing):
    u, c = playing, playing.c
    u.job.advance.return_value = match_chat.Outcome("窗口变化", False, "open_cancelled")
    c.match_key.callback()
    u.pending.pop()()
    assert c.match_cooldown <= u.clock() and c.match_request is None
    assert not c.input_timer.isActive()
    c.match_key.callback()
    assert len(u.pending) == 1


@pytest.mark.parametrize("change", ["tab", "deadline", "roster", "stale"])
def test_gap_after_first_row_does_not_resume_after_interruption(playing, monkeypatch, change):
    u, c = playing, playing.c
    u.job.advance.side_effect = [60, 230, 60, 260, 60, 600]
    u.job.cancel.return_value = match_chat.Outcome("已停止后续输入", True, "open_cancelled")
    c.match_key.callback()
    u.pending.pop()()
    for delay in (60, 230, 60, 260, 60):
        assert c.input_timer.isActive() and c.input_timer.interval() == delay
        c.input_timer.stop()
        u.clock.return_value += delay / 1000
        c.input_timer.timeout.emit()
    assert c.input_timer.isActive() and c.input_timer.interval() == 600
    assert c.match_request and c.input_job is u.job
    if change == "tab":
        monkeypatch.setattr(match_chat, "busy", lambda ignore=(): True)
        c.poll_guide_keys()
        monkeypatch.setattr(match_chat, "busy", lambda ignore=(): False)
    elif change == "deadline":
        u.clock.return_value = c.match_request.deadline
        c.observed_at = u.clock()
        c.tick()
    elif change == "roster":
        c.events.game.emit(replace(game(), match_seats=game().match_seats[::-1]))
    else:
        u.clock.return_value += 3
        c.tick()
    assert c.input_job is None and c.match_request is None and not c.input_timer.isActive()
    c.input_timer.timeout.emit()
    c.match_key.callback()
    assert not u.pending and u.job.advance.call_count == 6
    u.job.cancel.assert_called_once()
    u.job.restore.assert_called_once()


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("receipt", ["missing", "unconfirmed", "retained"])
def test_show_only_matching_draft_detail_and_never_replay_receipt(flow, monkeypatch, changed, receipt):
    u, c = flow, flow.c
    display = Mock()
    monkeypatch.setattr(u.draft, "set_report_detail", display)
    roster = solo().draft_seats
    u.worker.return_value = Result("本机核对结果", "短简报", receipt != "retained",
                                   "完整的选人简报", roster, receipt)
    c.report_key.callback()
    if changed:
        c.events.game.emit(replace(solo(), hero_id="85", team_ids=["85"],
                                   draft_seats=(replace(roster[0], hero="85"),)))
        display.reset_mock()
    u.pending.pop()()
    if changed:
        display.assert_not_called()
    else:
        display.assert_called_once_with("完整的选人简报")
    assert "本机核对结果" in u.draft.report_status.text()
    assert c.draft_intent is None and c.report_cooldown > u.clock()
    u.enter()
    u.advance(5)
    assert not u.pending and not u.submit.called
