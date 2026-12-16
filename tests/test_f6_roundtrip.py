"""Same-match F6 from synthetic Win32 events to two independent test receivers.

No game, network, desktop key injection or system clipboard. Keep controller,
history aggregation, both formatters, the clipboard lease and Submission real.
"""
from copy import copy
from dataclasses import replace
import socket
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from haikesi import app, controller, draft_chat, live, match_chat
from haikesi.data import DataStore
from haikesi.runtime import Settings, resources
from haikesi.vision import window as win
from test_draft_chat import scenario
from test_report_clipboard import OWNER, SECRET, TEXT, sim, wide
from test_report_hotkey import F6, deliver, keys


TAB = 0x09
SEATS = (("奥恩", "纯牛马"), ("布隆", "下等马"), ("凯特琳", "中等马"),
         ("金克丝", "上等马"), ("德莱文", "千里马"))


def check_lines(text, *, playing=False, seats=SEATS):
    assert text.count("\n") == 4
    icons = ("🐂", "🐴", "🐎", "🏇", "🦄")
    prefixes = [name if playing else f"{n}楼 {icons[n - 1]}" for n, (name, _) in enumerate(seats, 1)]
    assert ("楼" in text) != playing
    assert text.split("\n") == [
        f"{prefixes[0]} 纯牛马 | 海斗胜率20% | KDA 5.0",
        f"{prefixes[1]} 下等马 | 海斗胜率40% | KDA 3.3",
        f"{prefixes[2]} 中等马 | 海斗胜率60% | KDA 2.5",
        f"{prefixes[3]} 上等马 | 海斗胜率80% | KDA 2.0",
        f"{prefixes[4]} 千里马 | 海斗胜率100% | KDA 1.7",
    ]
    assert not any(token in text for token in ("user-", "must-not-appear", SECRET, "/all"))
    for name, title in seats:
        assert (name in text) == playing and text.count(title) == 1


class TeamChat:
    """Decode emitted packets independently, committing text only on the second Enter."""
    def __init__(self, keys, clipboard):
        self.keys, self.clipboard = keys, clipboard
        self.edit = None
        self.messages = []
        self.pastes = 0

    def receive(self, count, events, _size):
        for event in events:
            key = event.payload.keyboard
            assert event.kind == 1 and not key.vk and key.flags in (4, 6, 8, 10)
            if key.flags & 4:
                assert self.edit is not None
                if not key.flags & 2:
                    self.edit += chr(key.scan)
                continue
            vk = {0x1C: 13, 0x1D: 17, 0x2F: 86}[key.scan]
            if key.flags & 2:
                self.keys.down.remove(vk)
                continue
            assert vk not in self.keys.down
            self.keys.down.add(vk)
            if vk == 13:
                if self.edit is None:
                    self.edit = ""
                else:
                    # KEYEVENTF_UNICODE input arrives as UTF-16 code units.
                    self.messages.append(self.edit.encode("utf-16-le", "surrogatepass").decode("utf-16-le"))
                    self.edit = None
            elif vk == 86:
                assert 17 in self.keys.down and self.edit is not None
                self.edit += self.clipboard.content().decode("utf-16-le").rstrip("\0")
                self.pastes += 1
        return count


class Match:
    def __init__(self, c, keys, receiver, scenario, work):
        self.c, self.keys, self.chat, self.room, self.work = c, keys, receiver, scenario, work
        self.client = copy(scenario.client)  # Selection closes its own client.
        self.state = replace(scenario.initial, in_game=True, phase="InProgress", draft_room="",
                             draft_seats=(), draft_slots=None, match_seats=scenario.initial.draft_seats)
        self.client._last = self.state

    def advance(self, ms):
        self.keys.ms += ms
        self.c.observed_at = self.c.companion.last_live = self.keys.ms / 1000

    def press(self, binding, *, native_first=False):
        self.advance(250)
        timestamp = self.keys.ms
        self.keys.down.add(F6)
        if native_first:
            assert deliver(binding, timestamp)
        self.c.poll_guide_keys()
        assert deliver(binding, timestamp)
        self.advance(40)
        self.keys.down.remove(F6)
        self.c.poll_guide_keys()
        assert deliver(binding, timestamp)  # Delayed duplicate after physical release.

    def run(self, expected):
        assert [name for name, _ in self.work] == [expected]
        self.work.pop()[1]()

    def draft(self, *, native_first=False):
        self.press(self.c.report_key, native_first=native_first)
        self.run("champ-select-report")
        assert len(self.room.posts) == 1
        url, opts = self.room.posts[0]
        assert url.endswith("/conversations/draft-A@champ-select.pvp.net/messages")
        assert opts["json"]["type"] == "chat"
        check_lines(opts["json"]["body"])

    def enter(self):
        self.advance(1000)
        self.c.events.game.emit(replace(self.state, phase="GameStart"))
        assert not any(key.registered for key in self.c.shortcuts)
        self.c.events.game.emit(self.state)
        assert self.c.match_key.registered and not self.c.report_key.registered
        self.c.report_client = self.client
        self.c.companion.live = live.LiveReader(self.c.store).read(self.state.hero_id)
        self.advance(100)
        self.c.tick()

    def step(self):
        timer = self.c.input_timer
        assert timer.isActive() and isinstance(self.c.input_job, match_chat.Submission)
        self.advance(timer.interval())
        self.c.poll_guide_keys()
        timer.stop()
        timer.timeout.emit()

    def finish(self, seats=SEATS):
        for _ in range(36):
            if self.c.input_job is None:
                break
            self.step()
        assert not self.c.input_job and not self.c.match_request
        self.advance(600)
        self.c.tick()
        assert not self.c.restore_job and not self.keys.down and self.chat.edit is None
        assert len(self.chat.messages) == 5
        assert all(s.startswith("/team ") and s.isprintable() for s in self.chat.messages)
        text = "\n".join(s.removeprefix("/team ") for s in self.chat.messages)
        check_lines(text, playing=True, seats=seats)
        if self.room.posts:
            draft = self.room.posts[0][1]["json"]["body"]
            for before, after, (name, _) in zip(draft.split("\n"), text.split("\n"), seats, strict=True):
                # Replace the draft seat and emoji together, preserving title and stats.
                assert after == name + " " + before.split(" ", 2)[2]
        assert self.chat.clipboard.content() == wide(SECRET)


@pytest.fixture
def match(tmp_path, monkeypatch, keys, sim, scenario):
    qt = QApplication.instance() or QApplication([])
    work = []
    original_start = threading.Thread.start

    def schedule(thread):
        if thread.name in ("match-report", "champ-select-report"):
            work.append((thread.name, thread.run))
        elif thread.name.startswith(("match-history", "draft-history")):
            original_start(thread)
        # No controller poller, Live Reader thread or capture thread.

    monkeypatch.setattr(threading.Thread, "start", schedule)
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network forbidden"))
    monkeypatch.setattr(app.QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    monkeypatch.setattr(win, "find_game_window", lambda: None)
    monkeypatch.setattr(win, "find_client_window", lambda: 999)
    monkeypatch.setattr(win, "foreground_window", lambda: 123)
    monkeypatch.setattr(win, "is_foreground", lambda _: True)
    monkeypatch.setattr(win, "client_rect", lambda _: win.Rect(0, 0, 1920, 1080))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(match_chat, "game_target", lambda: (123,))
    monkeypatch.setattr(match_chat, "game_focus", lambda handle: handle == 123)
    monkeypatch.setattr(controller, "time", SimpleNamespace(monotonic=lambda: keys.ms / 1000))
    monkeypatch.setattr(match_chat, "monotonic", lambda: keys.ms / 1000)
    monkeypatch.setattr(live, "_snapshot", lambda: {
        "activePlayer": {"summonerName": "fake0"},
        "allPlayers": [{"summonerName": f"fake{i}", "championId": seat.hero, "team": "ORDER"}
                       for i, seat in enumerate(scenario.initial.draft_seats)],
        "gameData": {"gameTime": 4},
    })
    send = draft_chat.send_report
    monkeypatch.setattr(draft_chat, "send_report",
                        lambda *args: send(*args, client_factory=lambda _: scenario.client))
    sim.replace({TEXT: wide(SECRET)})
    receiver = TeamChat(keys, sim)
    keys.user.GetClipboardSequenceNumber.side_effect = lambda: sim.sequence
    keys.user.SendInput.side_effect = receiver.receive
    store = DataStore(resources() / "tencent", tmp_path / "cache", client=object())
    settings = Settings(tmp_path)
    settings.set("auto_update", False)
    view = app.MainWindow(store, settings)
    monkeypatch.setattr(view, "winId", lambda: OWNER)
    c = controller.Controller(view, store, settings, resources(), tmp_path, pure_mode=True)
    c.timer.stop()
    c.detail.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(c.draft_rates, "sync", Mock())
    monkeypatch.setattr(c.draft_notice, "present", Mock())
    monkeypatch.setattr(c.match_notice, "present", Mock())
    monkeypatch.setattr(c.match_notice, "isVisible", lambda: True)
    try:
        c.events.game.emit(scenario.initial)
        assert c.report_key.registered and not c.match_key.registered
        monkeypatch.setattr(win, "find_game_window", lambda: 123)
        yield Match(c, keys, receiver, scenario, work)
    finally:
        keys.ms += 1000
        c.shutdown()
        view.close()
        qt.processEvents()


@pytest.mark.parametrize("paste", [True, False])
def test_manual_draft_then_fresh_manual_match_report(match, paste):
    m, c = match, match.c
    if not paste:
        m.chat.clipboard.replace({TEXT: wide(SECRET), 2: b"image"})
    m.draft(native_first=paste)
    assert c.draft_intent is None and "核对到" in c.companion.draft.report_status.text()
    m.press(c.report_key)
    assert not m.work and len(m.room.posts) == 1
    m.enter()
    assert not m.work and not m.chat.messages
    assert not deliver(c.match_key, m.keys.ms, ident=c.report_key.ident)
    m.press(c.match_key, native_first=not paste)
    m.run("match-report")
    m.finish()
    assert m.chat.pastes == 5 * int(paste)
    if not paste:
        assert m.chat.clipboard.content(2) == b"image" and not m.chat.clipboard.writes
    m.press(c.match_key)
    assert not m.work and len(m.chat.messages) == 5 and len(m.room.posts) == 1


def test_late_champion_trade_uses_current_names_but_keeps_each_players_stats(match):
    m = match
    m.draft()
    team = list(m.state.match_seats)
    team[1], team[2] = replace(team[1], hero=team[2].hero), replace(team[2], hero=team[1].hero)
    m.state = replace(m.state, match_seats=tuple(team), team_ids=[seat.hero for seat in team])
    m.client._last = m.state
    m.enter()
    m.press(m.c.match_key)
    m.run("match-report")
    m.finish((SEATS[0], ("凯特琳", "下等马"), ("布隆", "中等马"), *SEATS[3:]))


@pytest.mark.parametrize("status", [None, 204, 500, 403])
def test_only_confirmed_failure_after_f6_retries_once(match, status):
    m, c = match, match.c
    if status:
        m.room.status = status
        m.draft()
    m.enter()
    if status == 403:
        m.run("match-report")
        assert c.countdown and c.match_request.automatic
        m.advance(2999)
        c.tick()
        assert m.chat.edit is None and not m.chat.messages
        m.advance(2)
        c.tick()
        m.finish()
    m.advance(12000)
    c.tick()
    assert not m.work and c.draft_intent is None
    assert len(m.chat.messages) == 5 * int(status == 403)


@pytest.mark.parametrize("action", ["esc", "tab", "copy"])
def test_interrupt_after_first_seat_stops_all_remaining_lines(match, action):
    m, c = match, match.c
    m.enter()
    m.press(c.match_key)
    m.run("match-report")
    # The first Enter-down ran synchronously when the worker finished.
    for _ in range(5):
        m.step()
    first = "/team 奥恩 纯牛马 | 海斗胜率20% | KDA 5.0"
    assert m.chat.messages == [first] and m.chat.edit is None
    if action == "copy":
        m.chat.clipboard.replace({TEXT: wide("新复制的内容")})
        m.step()
    else:
        key = TAB if action == "tab" else 0x1B
        m.keys.down.add(key)
        c.poll_guide_keys()
        m.keys.down.remove(key)
        c.poll_guide_keys()
    m.advance(12000)
    c.tick()
    assert not c.input_job and not c.match_request and not c.restore_job
    assert not m.work and m.chat.messages == [first] and m.chat.edit is None
    assert m.chat.clipboard.content() == wide("新复制的内容" if action == "copy" else SECRET)


@pytest.mark.parametrize("when", [
    "held", "held_through_release", "queued", "queued_before_poll", "lookup", "typing", "countdown",
])
def test_tab_blocks_or_interrupts_without_replaying_stale_f6(match, when):
    m, c = match, match.c
    if when == "countdown":
        m.room.status = 403
        m.draft()
    m.enter()
    if when in ("lookup", "typing"):
        m.press(c.match_key)
    if when in ("typing", "countdown"):
        m.run("match-report")
        if when == "typing":
            m.step()
            m.step()
            assert m.chat.edit.startswith("/team ") and not m.chat.messages
        else:
            assert c.countdown
    m.keys.down.add(TAB)
    c.poll_guide_keys()
    assert c.detail.isVisible()
    if when == "held":
        m.press(c.match_key)
        assert not m.work
    elif when == "held_through_release":
        m.keys.down.add(F6)
        c.poll_guide_keys()
    elif when == "lookup":
        m.run("match-report")
    m.advance(12)
    queued = m.keys.ms
    m.advance(8)
    m.keys.down.remove(TAB)
    if when == "queued_before_poll":
        # Native messages and the timer can run in either order on the UI thread.
        assert deliver(c.match_key, queued)
    c.poll_guide_keys()
    assert not c.detail.isVisible()
    if when == "held_through_release":
        m.keys.down.remove(F6)
        c.poll_guide_keys()
        assert deliver(c.match_key, queued)
    elif when == "queued":
        # Both edges of a short tap fell between two polls while Tab was held.
        assert deliver(c.match_key, queued)
    m.advance(12000)
    c.tick()
    assert not m.work and not m.chat.messages and not m.keys.down
    assert not c.match_request and not c.input_job and not c.restore_job
    assert m.chat.clipboard.content() == wide(SECRET)
    if when != "typing":
        # A new, intentional press after the guard clears still reaches the team.
        m.press(c.match_key, native_first=True)
        m.run("match-report")
        m.finish()
