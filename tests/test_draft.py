"""Synthetic selection state, no connection to a client or a game."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from haikesi.draft import DraftPanel, draft_tier, gaps
from haikesi.game import GameClient, GameState


@pytest.mark.parametrize("rank,expected", [(1, "S"), (10, "S"), (11, "A"), (30, "A"),
    (31, "B"), (60, "B"), (61, "C"), (100, "C"), (101, "—"), (0, "—"), (True, "—"), (None, "—")])
def test_tier_boundaries(rank, expected):
    assert draft_tier(rank, 100) == expected
    assert draft_tier(rank, 0) == "—"


def test_partial_roles_do_not_invent_gaps():
    roles = {"1": {"mage"}, "2": {"tank", "support"}, "3": {"marksman"}}
    assert not gaps([], roles)
    assert not gaps(["1", "unknown"], roles)
    assert gaps(["1", "2"], roles) == ("射手",)
    assert not gaps(["1", "2", "3"], roles)


def test_bench_not_mixed_with_team_and_reset_at_game_start():
    client = GameClient()
    client._connection = Mock(root=Path("."))
    select = {"localPlayerCellId": 0, "myTeam": [{"cellId": 0, "championId": 51}],
              "benchChampions": [None, {"championId": "157"}, {"championId": 157},
                                 {"championId": 0}, {"championId": True}, {"championId": 4}]}
    fake = {"/lol-gameflow/v1/gameflow-phase": "ChampSelect",
            "/lol-gameflow/v1/session": {"gameData": {"gameId": 1, "queue": {"id": 2400}}},
            "/lol-champ-select/v1/session": select}
    with patch.object(client, "_get", side_effect=fake.__getitem__):
        state = client.poll()
        assert state.bench_ids == ["157", "4"] and state.team_ids == ["51"] and state.hero_id == "51"
        select["benchEnabled"] = False
        assert not client.poll().bench_ids
        select["benchEnabled"] = True
        assert client.poll().bench_ids
        fake["/lol-gameflow/v1/gameflow-phase"] = "GameStart"
        assert not client.poll().bench_ids
    client.close()


def test_offscreen_draft_panel():
    subprocess.run([sys.executable, "-B", "-m", "tests.test_draft"],
                   cwd=Path(__file__).resolve().parents[1], timeout=35, check=True,
                   env=dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_SCALE_FACTOR="1"))


if __name__ == "__main__":
    from haikesi.main import _block_network, _qt
    from haikesi.data import DataStore
    from haikesi.runtime import resources
    block = _block_network()
    app = _qt()
    root = resources() / "tencent"
    store = DataStore(root, root)
    panel = DraftPanel(store)
    panel.resize(555, 309)
    panel.show()
    app.processEvents()
    assert panel.list.topLevelItem(0).childCount() == len(store.heroes())
    panel.search.setText("Caitlyn")
    assert panel.preview_id == "51" and "凯特琳" in panel.preview.toPlainText()
    panel.search.setText("unknownhero")
    assert panel.preview_id is None
    state = GameState(connected=True, phase="ChampSelect", is_hex=True, game_id="1",
                      hero_id="157", team_ids=["157", "4", "51"], bench_ids=["223", "157", "523"])
    panel.refresh(state)
    assert panel.preview_id == "157" and panel.bench == ("223", "523")
    assert not panel.search.text()
    panel.list.setCurrentItem(panel.list.topLevelItem(1).child(0))
    app.processEvents()
    assert panel.preview_id == "223" and state.hero_id == "157"
    rendered = panel.preview.toPlainText()
    assert all(word in rendered for word in ("助手流派", "核心强化", "常规加点", "玩法提示", "搭档"))
    with patch.object(store, "hero_detail") as detail, patch.object(store, "heroes") as heroes:
        for _ in range(60):
            panel.refresh(state)
        assert panel.preview_id == "223"
        detail.assert_not_called()
        heroes.assert_not_called()
    panel.list.setCurrentItem(panel.list.topLevelItem(1).child(1))
    assert "升级提升属性" in panel.preview.toPlainText()
    state.bench_ids.clear()
    panel.refresh(state)
    assert panel.preview_id in state.team_ids
    assert not panel.grab().isNull()
    panel.refresh(GameState())
    assert not panel.selecting and not panel.bench
    panel.hide()
    assert not block["attempts"]
