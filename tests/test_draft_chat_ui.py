"""Qt draft report controls with simulated seats, key callbacks and worker results."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from haikesi import draft_chat
from haikesi.app import HotkeyFilter, MainWindow, SettingsDialog, read_options
from haikesi.controller import Controller
from haikesi.data import DataStore
from haikesi.game import DraftSeat, GameState
from haikesi.runtime import Settings, resources


def selection():
    team = ["516", "201", "51", "222", "119"]
    return GameState(connected=True, phase="ChampSelect", hero_id=team[0], team_ids=team,
                     game_id="100", queue_id=2400, is_hex=True, draft_room="sample-room",
                     draft_seats=tuple(DraftSeat(i, hero, f"fake-{i}") for i, hero in enumerate(team)))


@pytest.fixture()
def ui(tmp_path, monkeypatch, request):
    app = QApplication.instance() or QApplication([])
    pending = []
    keys = {}
    foreground = Mock(return_value=True)
    clock = Mock(return_value=100.0)
    success = draft_chat.Result("模拟队聊已发送", "模拟消息")
    worker = Mock(side_effect=lambda _, store, limit, active: success if active() else draft_chat.Result("已取消"))

    def register(key, name):
        keys[key] = (name, key.modifiers)
        return True

    def enqueue(thread):
        # Polling and image capture never run. Only execute the report callback on demand.
        if thread.name == "champ-select-report":
            pending.append(thread.run)

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected game client or network access")

    monkeypatch.setattr("threading.Thread.start", enqueue)
    monkeypatch.setattr("requests.Session.request", forbidden)
    monkeypatch.setattr("haikesi.game.GameClient.poll", forbidden)
    monkeypatch.setattr("haikesi.game.GameClient.post_draft_report", forbidden)
    monkeypatch.setattr("haikesi.controller.time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(draft_chat, "send_report", worker)
    monkeypatch.setattr(HotkeyFilter, "register", register)
    monkeypatch.setattr(HotkeyFilter, "unregister", lambda key: keys.pop(key, None))
    monkeypatch.setattr("haikesi.app.QSystemTrayIcon.isSystemTrayAvailable", lambda: False)
    monkeypatch.setattr("haikesi.vision.window.find_game_window", lambda: None)
    monkeypatch.setattr("haikesi.vision.window.find_client_window", lambda: 999)
    monkeypatch.setattr("haikesi.vision.window.is_foreground", foreground)
    store = DataStore(resources() / "tencent", tmp_path / "cache", client=object())
    settings = Settings(tmp_path)
    settings.set("auto_update", False)
    view = MainWindow(store, settings)
    monkeypatch.setattr(view, "isActiveWindow", lambda: False)
    c = Controller(view, store, settings, resources(), tmp_path, offline=getattr(request, "param", False),
                   pure_mode=True)
    c.timer.stop()
    try:
        yield SimpleNamespace(c=c, draft=c.companion.draft, pending=pending, worker=worker,
                              keys=keys, clock=clock, foreground=foreground)
    finally:
        c.shutdown()
        view.close()
        app.processEvents()


def save_settings(c, games, enabled):
    dialog = SettingsDialog(c.settings, c.view)
    toggle = dialog.controls["report_enabled"]
    samples = dialog.report_games
    assert [samples.itemData(i) for i in range(samples.count())] == [20, 50, 100]
    toggle.setChecked(True)
    samples.setCurrentIndex(samples.findData(games))
    toggle.setChecked(enabled)
    assert samples.isEnabled() == enabled
    dialog.save.click()
    c.view.options = read_options(Settings(c.directory))
    assert c.view.options["report_games"] == games
    assert c.view.options["report_enabled"] is enabled
    c.view.settings_changed.emit()


def test_draft_settings_persist_scope_without_exposing_controls(ui):
    c, draft = ui.c, ui.draft
    assert c.view.options["report_games"] == 50
    c.events.game.emit(selection())
    for games in [20, 100, 50]:
        save_settings(c, games, enabled=True)
        assert ui.keys[c.report_key] == ("F6", 0)
        assert draft.report_bar.isHidden() and not draft.report_status.text()
        assert draft.report_button.isHidden() and not draft.report_button.toolTip()
        hint = c.view.hotkey_hint.text() + c.view.hotkey_hint.toolTip()
        assert not any(term in hint for term in ("F6", "F7", "F8", "队聊", "简报"))
    save_settings(c, 100, enabled=False)
    assert c.report_key not in ui.keys and draft.report_bar.isHidden()
    assert not draft.report_button.isEnabled()
    draft.report_button.click()
    c.report_key.callback()
    assert not ui.pending
    save_settings(c, 20, enabled=True)
    assert draft.report_bar.isHidden()
    c.report_key.callback()
    ui.pending.pop()()
    assert ui.worker.call_args.args[2] == 20


def test_five_seats_button_shortcut_busy_and_cooldown(ui):
    c, draft = ui.c, ui.draft
    state = selection()
    c.events.game.emit(replace(state, draft_seats=state.draft_seats[:4]))
    assert not draft.report_button.isEnabled()
    c.report_key.callback()
    assert not ui.pending and "正在等待" in draft.report_status.text()
    # Leaving the window cancels an unfulfilled hotkey while assembling the team.
    ui.foreground.return_value = False
    c.tick()
    ui.foreground.return_value = True
    c.events.game.emit(state)
    assert draft.report_button.isHidden() and draft.report_button.isEnabled()
    ui.foreground.return_value = False
    c.report_key.callback()
    assert not ui.pending  # Neither entering champ select nor an unrelated app can trigger it.
    ui.foreground.return_value = True
    draft.report_button.click()
    assert not draft.report_button.isEnabled()
    assert len(ui.pending) == 1 and "正在" in draft.report_status.text()
    assert not draft.report_bar.isHidden() and draft.report_button.isHidden()
    c.events.game.emit(replace(state))
    c.report_key.callback()
    draft.report_button.click()
    assert len(ui.pending) == 1
    ui.pending.pop()()
    assert ui.worker.call_count == 1
    assert ui.worker.call_args.args[:3] == (state, c.store, 50)
    assert draft.report_button.isEnabled() and "模拟队聊已发送" in draft.report_status.text()
    assert draft.report_button.isHidden()
    c.report_key.callback()
    draft.report_button.click()
    assert not ui.pending and "稍后" in draft.report_status.text()
    ui.clock.return_value += 6
    c.report_key.callback()
    assert len(ui.pending) == 1
    ui.pending.pop()()
    assert ui.worker.call_count == 2


def test_wait_for_current_chat_binding_before_enabling_send(ui):
    c, draft = ui.c, ui.draft
    state = selection()
    c.events.game.emit(replace(state, draft_room=""))
    assert draft.report_bar.isHidden() and not draft.report_button.isEnabled()
    c.report_key.callback()
    assert not ui.pending and "等待" in draft.report_status.text()
    assert "F6" not in draft.report_status.text()
    c.events.game.emit(state)
    assert not draft.report_button.isEnabled() and len(ui.pending) == 1
    c.report_key.callback()
    assert len(ui.pending) == 1
    ui.pending.pop()()
    assert "模拟队聊已发送" in draft.report_status.text()
    c.events.game.emit(replace(state, draft_room=""))
    assert draft.report_bar.isHidden() and not draft.report_button.isEnabled()


def test_previous_draft_cannot_update_the_new_report(ui):
    c, draft = ui.c, ui.draft
    state = selection()
    c.events.game.emit(state)
    c.report_key.callback()
    stale = ui.pending.pop()
    c.events.game.emit(replace(state, game_id="101", draft_room="new"))
    assert draft.report_button.isEnabled() and c.report_request is None
    draft.report_button.click()
    stale()
    assert ui.worker.call_args.args[3]() is False
    assert not draft.report_button.isEnabled() and "正在" in draft.report_status.text()
    ui.pending.pop()()
    assert "模拟队聊已发送" in draft.report_status.text()
    c.events.game.emit(GameState(connected=True, phase="Lobby"))
    assert draft.report_bar.isHidden()
    c.report_key.callback()
    assert not ui.pending


def test_key_conflict_does_not_offer_an_alternative_button(ui, monkeypatch):
    c, draft = ui.c, ui.draft
    monkeypatch.setattr(HotkeyFilter, "register", lambda key, name: key is not c.report_key)
    c.apply_settings()
    c.events.game.emit(selection())
    assert draft.report_bar.isHidden() and draft.report_button.isHidden()
    assert not draft.report_status.text()
    c.report_key.callback()
    assert not ui.pending


def test_failure_does_not_send_again(ui):
    c, draft = ui.c, ui.draft
    c.events.game.emit(selection())
    ui.worker.side_effect = RuntimeError("sample-private-exception")
    c.report_key.callback()
    ui.pending.pop()()
    assert "sample-private-exception" not in draft.report_status.text()
    assert "确认" in draft.report_status.text()
    assert draft.report_button.isEnabled() and not ui.pending
    ui.worker.assert_called_once()


def test_disabling_during_lookup_cancels_in_flight_send(ui):
    c, draft = ui.c, ui.draft
    c.events.game.emit(selection())
    draft.report_button.click()
    save_settings(c, 50, enabled=False)
    assert draft.report_bar.isHidden() and c.report_request is None
    ui.pending.pop()()
    assert not ui.worker.call_args.args[3]()
    assert c.report_cooldown == 0 and not ui.pending


def test_apply_settings_during_query_keeps_button_busy(ui):
    c, draft = ui.c, ui.draft
    c.events.game.emit(selection())
    draft.report_button.click()
    save_settings(c, 100, enabled=True)
    assert not draft.report_button.isEnabled() and "正在" in draft.report_status.text()
    c.report_key.callback()
    assert len(ui.pending) == 1
    ui.pending.pop()()
    # A new setting affects subsequent reports, never a query already in progress.
    assert ui.worker.call_args.args[2] == 50
    assert draft.report_button.isEnabled()


def test_reenable_and_send_on_same_game_snapshot_discards_cancelled_result(ui):
    c, draft = ui.c, ui.draft
    c.events.game.emit(selection())
    draft.report_button.click()
    stale = ui.pending.pop()
    save_settings(c, 20, enabled=False)
    assert not draft.report_button.isEnabled()
    save_settings(c, 20, enabled=True)
    # No new game poll between cancelling the old query and dispatching its replacement.
    c.report_key.callback()
    assert len(ui.pending) == 1
    stale()
    assert ui.worker.call_args.args[3]() is False
    assert not draft.report_button.isEnabled() and "正在" in draft.report_status.text()
    assert c.report_cooldown == 0
    ui.pending.pop()()
    assert "模拟队聊已发送" in draft.report_status.text()
    assert ui.worker.call_args.args[2] == 20


@pytest.mark.parametrize("ui", [True], indirect=True)
def test_offline_mode_disables_team_chat_even_with_setting_enabled(ui):
    c, draft = ui.c, ui.draft
    save_settings(c, 100, enabled=True)
    c.events.game.emit(selection())
    assert c.report_key not in ui.keys and draft.report_bar.isHidden()
    assert not draft.report_button.isEnabled()
    draft.report_button.click()
    c.report_key.callback()
    assert not ui.pending and not ui.worker.called


def test_draft_hotkey_released_on_alt_tab_and_on_start(ui):
    c = ui.c
    assert not ui.keys
    c.events.game.emit(selection())
    assert ui.keys == {c.report_key: ("F6", 0), c.draft_coach_key: ("F8", 0)}
    ui.foreground.return_value = False
    c.tick()
    assert not ui.keys
    c.report_key.callback()
    ui.foreground.return_value = True
    c.tick()
    assert ui.keys == {c.report_key: ("F6", 0), c.draft_coach_key: ("F8", 0)}
    c.events.game.emit(replace(selection(), phase="GameStart", in_game=True))
    assert not ui.keys and not ui.pending


@pytest.mark.parametrize("enabled", [True, False])
def test_hold_tab_in_game_does_not_consume_key_or_send_chat(ui, monkeypatch, enabled):
    from PySide6.QtCore import Qt
    from haikesi.vision import window as win
    c = ui.c
    c.view.options["report_enabled"] = enabled
    c.apply_settings()
    down = set()
    monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda vk: vk in down))
    monkeypatch.setattr(win, "find_game_window", lambda: 123)
    monkeypatch.setattr(win, "client_rect", lambda hwnd: win.Rect(-2560, 0, 2560, 1440))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    c.detail.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    state = replace(selection(), phase="InProgress", in_game=True)
    c.events.game.emit(state)
    expected = {}
    if enabled:
        expected.update({c.match_key: ("F6", 0), c.opponent_key: ("F7", 0), c.match_coach_key: ("F8", 0)})
    assert ui.keys == expected
    assert c.guide_timer.isActive()
    assert c.current_context is None
    for key in (0x76, ord("G"), ord("H"), ord("J")):
        down.update([key, 0x11])
        c.poll_guide_keys()
        assert not c.detail.isVisible()
        down.clear()
    down.add(9)
    c.poll_guide_keys()
    assert c.detail.isVisible() and c.detail._hero.name == "奥恩"
    target = c.detail._presented_rect
    assert -2560 * .215 <= target.left < target.right < 0 and 0 < target.top < target.bottom < 1440
    for _ in range(10):
        c.tick()
        c.poll_guide_keys()
        assert c.detail.isVisible() and c.detail._presented_rect == target
    for mod in (0x12, 0x11, 0x10, 0x5b, 0x5c, 0x1b):
        down.add(mod)
        c.poll_guide_keys()
        assert not c.detail.isVisible()
        down.remove(mod)
    down.clear()
    c.poll_guide_keys()
    assert not c.detail.isVisible()
    down.add(9)
    c.poll_guide_keys()
    c.toggle_pause()
    c.tick()
    c.poll_guide_keys()
    assert not c.detail.isVisible() and c.current_context is None
    c.toggle_pause()
    c.poll_guide_keys()
    assert c.detail.isVisible()
    ui.foreground.return_value = False
    c.poll_guide_keys()
    assert not ui.keys and not c.detail.isVisible() and not c.guide_timer.isActive()
    ui.foreground.return_value = True
    c.tick()
    c.poll_guide_keys()
    assert c.detail.isVisible()
    c.events.game.emit(GameState(True, "EndOfGame"))
    assert not c.detail.isVisible()
    assert not ui.pending and not ui.worker.called


def test_f6_cancels_when_leaving_champion_select_before_history_returns(ui):
    c = ui.c
    c.events.game.emit(selection())
    c.report_key.callback()
    stale = ui.pending.pop()
    ui.foreground.return_value = False
    c.tick()
    ui.foreground.return_value = True
    c.tick()
    stale()
    assert not ui.worker.call_args.args[3]() and c.report_request is None
    assert "已发送" not in c.companion.draft.report_status.text()


def test_conflict_never_claims_an_alternate_key_or_disables_tab(ui, monkeypatch):
    from PySide6.QtCore import Qt
    from haikesi.vision import window as win
    c = ui.c
    c.detail.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    monkeypatch.setattr(win, "find_game_window", lambda: 123)
    monkeypatch.setattr(win, "client_rect", lambda hwnd: win.Rect(0, 0, 1920, 1080))
    monkeypatch.setattr(win, "set_window_rect", Mock())
    monkeypatch.setattr(c, "match_feedback", Mock())
    monkeypatch.setattr(HotkeyFilter, "register", lambda key, name: False)
    monkeypatch.setattr(HotkeyFilter, "_down", staticmethod(lambda vk: vk == 9))
    c.events.game.emit(replace(selection(), phase="InProgress", in_game=True))
    hint = c.view.hotkey_hint.text() + c.view.hotkey_hint.toolTip()
    assert not any(term in hint for term in ("F6", "F7", "F8", "队聊", "简报", "被占用"))
    c.match_feedback.assert_not_called()
    assert not ui.keys and c.guide_timer.isActive()
    c.poll_guide_keys()
    assert c.detail.isVisible() and not ui.pending
