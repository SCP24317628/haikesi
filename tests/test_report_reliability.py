"""Replay slow local history responses and the UI timers without real desktop input."""
import json
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from haikesi import game, match_chat as chat
from haikesi.app import HotkeyFilter
from haikesi.report_status import ReportStatus
from test_draft_chat import scenario
from test_match_chat import playing, message, store, ui


def test_five_slow_first_pages_all_ranked_before_sending(scenario, store, monkeypatch):
    get = scenario.get
    delays = [.78, 1.52, 1.53, 2.24, 2.81]
    first_pages = set()

    def cold(url, **kwargs):
        hit = re.search(r"user-(\d)/matches\?begIndex=(\d+)", url)
        if hit:
            user, offset = map(int, hit.groups())
            if offset:
                raise requests.Timeout("never lose the verified first page")
            first_pages.add(user)
            if delays[user] > kwargs["timeout"][1]:
                raise requests.Timeout("first page")
        return get(url, **kwargs)

    monkeypatch.setattr(scenario, "get", cold)
    result = scenario.send(store)
    assert first_pages == set(range(5)) and result.valid_count == 5
    assert len(scenario.posts) == 1 and "5 人已分档" in result.status
    body = scenario.posts[0][1]["json"]["body"]
    assert body == result.text and body.count("20场") >= 5
    assert all(body.count(t) == 1 for t in ("千里马", "上等马", "中等马", "下等马", "纯牛马"))


def test_do_not_continue_paging_past_budget(scenario, monkeypatch):
    now = Mock(return_value=0.)
    monkeypatch.setattr(game, "time", SimpleNamespace(monotonic=now))
    seat = scenario.initial.draft_seats[0]
    pages = scenario.client.draft_history(seat, lambda: True)
    assert len(next(pages)[1]) == 20
    now.return_value = 6.
    assert list(pages) == []
    assert sum("/matches?" in url for url in scenario.requests) == 1


def test_only_one_valid_history_explains_no_ranking(scenario, store):
    scenario.private = {0, 1, 3, 4}
    result = scenario.send(store)
    assert result.valid_count == 1 and "1/5" in result.status and "未分档" in result.status
    assert "千里马" not in result.text and "纯牛马" not in result.text


@pytest.mark.parametrize("cancel", [None, "open", "body", "focus"])
@pytest.mark.parametrize("paste", [True, False])
def test_real_controller_timers_with_held_report_keys(playing, monkeypatch, cancel, paste):
    u, c = playing, playing.c
    active, actions = set(), []
    lease = Mock()
    lease.current.return_value = lease.restore.return_value = True

    def write(events):
        for e in events:
            k = e.payload.keyboard
            assert k.vk == 0 and k.flags in (4, 6, 8, 10)
            actions.append((k.scan, k.flags))
            if k.flags & 4:
                continue
            vk = {0x1C: 13, 0x1D: 17, 0x2F: 86}[k.scan]
            if k.flags & 2:
                active.remove(vk)
            else:
                assert vk not in active
                active.add(vk)
        return len(events)

    monkeypatch.setattr(chat, "_write", write)
    monkeypatch.setattr(chat, "game_focus", lambda h: h == 123)
    monkeypatch.setattr(chat, "submit", chat.Submission)
    monkeypatch.setattr(chat, "open_report", Mock(return_value=lease if paste else None))
    monkeypatch.setattr(chat, "monotonic", u.clock)
    monkeypatch.setattr(chat, "busy", lambda ignore=(): bool(active.difference(ignore)))
    monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda vk: vk in active))
    c.match_key.callback()
    u.clock.return_value += 11.90  # Less than the duration of the staged input remains.
    c.observed_at = u.clock()
    u.pending.pop()()
    assert active == {13}
    for phase in range(6):
        c.poll_guide_keys()
        c.tick()
        assert not c.chat_guard.editing and c.input_job is not None
        if (phase == 0 and cancel == "open") or (phase == 2 and cancel == "body"):
            active.add(27)
            c.poll_guide_keys()
            active.remove(27)
            break
        if phase == 2 and cancel == "focus":
            u.foreground.return_value = False
            c.poll_guide_keys()
            break
        delay = c.input_timer.interval()
        assert c.input_timer.isActive()
        c.input_timer.stop()
        u.clock.return_value += delay/1000
        c.input_timer.timeout.emit()
        if not c.input_job:
            break
    assert not active and c.input_job is None and c.match_request is None
    assert not u.pending and not c.input_timer.isActive()
    u.clock.return_value += .55
    c.tick()
    enter = [(0x1C, 8), (0x1C, 10)]
    body = ([(0x1D, 8), (0x2F, 8), (0x2F, 10), (0x1D, 10)] if paste else
            [(ord(ch), flags) for ch in "/team " + u.prepare.return_value.text for flags in (4, 6)])
    assert actions == enter + ([] if cancel == "open" else body) + ([] if cancel else enter)
    assert lease.restore.call_count == int(paste and cancel != "open")
    if cancel is None:
        c.match_key.callback()
        assert not u.pending and c.input_job is None and c.match_request is None
    trace = json.loads(c.report_status.path.read_text(encoding="utf8"))["events"]
    events = [r["event"] for r in trace]
    assert "manual" in events and "prepared" in events
    assert ("paste_attempted" in events) == (paste and cancel is None)
    assert ("keyboard_attempted" in events) == (not paste and cancel is None)
    if cancel is None:
        assert "cooldown" in events
    assert all(set(r) <= {"time", "event", "valid", "seats"} for r in trace)


def test_local_diagnostics_do_not_accept_chat_or_identifiers(tmp_path, monkeypatch):
    status = ReportStatus(tmp_path)
    for _ in range(60):
        status.record("manual", seats=5, flush=False)
    status.record("private-chat")
    status.record("retained", seats="private-player", valid=10000)
    data = status.path.read_text(encoding="utf8")
    assert len(json.loads(data)["events"]) == 48
    assert "private-" not in data and "valid" not in data
    monkeypatch.setattr("haikesi.report_status.atomic_json", Mock(side_effect=PermissionError))
    status.record("manual")
