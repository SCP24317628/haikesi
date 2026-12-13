"""Exercise the real writer, controller and bundled store entirely inside tmp_path."""
from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

from haikesi.builds import BuildWriter
from haikesi.controller import Controller
from haikesi.data import DataStore
from haikesi.game import GameState
from scripts.shop_audit import compare, snapshot
from test_controller import DeferredThread, harness


def test_midgame_start_reconnect_and_next_match_with_real_files(tmp_path):
    game = tmp_path / "模拟安装" / "Game"
    directory = game / "Config" / "Global" / "Recommended"
    directory.mkdir(parents=True)
    (game / "League of Legends.exe").touch()
    (game / "Config" / "ItemSets.json").write_bytes(b'{"title":"user"}')
    (directory / "!!!lolhexguide-4.json").write_bytes(b'{"title":"foreign"}')
    baseline = snapshot(game)
    c = harness()
    c.build_writer = BuildWriter(tmp_path / "state")
    c.store = DataStore(Path(__file__).resolve().parents[1] / "resources" / "tencent", tmp_path / "cache")
    c.state = GameState()
    c.active_hero = c.manual_hero = "157"
    c.last_root = None
    first = GameState(connected=True, phase="InProgress", in_game=True, is_hex=True, game_id="first",
                      queue_id=2400, game_root=game)

    def poll(state, expected_status=None):
        with patch("haikesi.controller.win.find_game_window", return_value=98 if state.in_game else None):
            Controller.on_game(c, state)
            if not expected_status:
                assert not DeferredThread.queue
                return
            assert len(DeferredThread.queue) == 1
            DeferredThread.queue.pop(0)()
            packet = c.events.builds.packets[-1]
            result = packet["result"]
            assert result["status"] == expected_status and result["shop_verified"] is False
            c.on_builds(packet)
            assert not DeferredThread.queue and not c.builds_busy

    def check(expected_alias):
        files = sorted(directory.glob("!!!haikesi-*.json"))
        if expected_alias is None:
            assert not files
        else:
            assert len(files) == 3
            assert all(json.loads(f.read_bytes())["championKey"] == expected_alias for f in files)
        assert compare(baseline, snapshot(game, [c.build_writer.state_dir]))["passed"]

    with patch.object(DeferredThread, "queue", []), patch("haikesi.controller.threading.Thread", DeferredThread):
        # A stored manual preference cannot authorize this game's shop files.
        poll(first)
        check(None)
        first = replace(first, hero_id="51")
        poll(first, "written")
        check("Caitlyn")
        assert c.late_shop_write
        # No second write while the same phase and data are still fresh.
        poll(first)
        (directory / "!!!haikesi-1.json").unlink()
        poll(replace(first, phase="Reconnect"), "written")
        check("Caitlyn")
        poll(first, "unchanged")
        end = replace(first, phase="EndOfGame", in_game=False, hero_id=None)
        poll(end, "cleaned")
        check(None)
        second = replace(end, phase="ChampSelect", game_id="second", hero_id="4")
        poll(second, "written")
        check("TwistedFate")
        poll(replace(second, hero_id="999999"), "no_data")
        check(None)
        second = replace(second, hero_id="50")
        poll(second, "written")
        check("Swain")
        assert not c.late_shop_write
        poll(replace(second, phase="GameStart", in_game=True), "unchanged")
        poll(replace(second, phase="InProgress", in_game=True), "unchanged")
        check("Swain")
        poll(replace(end, game_id="second"), "cleaned")
        check(None)
        assert not c.build_writer._paths(game)[1].exists()
