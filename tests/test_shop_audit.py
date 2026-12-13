from pathlib import Path

from haikesi.builds import BuildWriter
from scripts.shop_audit import compare, snapshot


def make_root(tmp_path):
    root = tmp_path / "Game"
    recommended = root / "Config/Global/Recommended"
    recommended.mkdir(parents=True)
    (root / "League of Legends.exe").write_bytes(b"test marker")
    (recommended / "user.json").write_bytes(b'{"title":"personal"}')
    (root / "Config/ItemSets.json").write_bytes(b'{"itemSets":[]}')
    return root, recommended


def test_snapshot_is_readonly_and_baseline_compare_detects_protected_change(tmp_path):
    root, recommended = make_root(tmp_path)
    before = snapshot(root)
    assert len(before["files"]) == 2 and not before["errors"]
    assert compare(before, snapshot(root))["passed"]
    (recommended / "user.json").write_bytes(b"changed")
    delta = compare(before, snapshot(root))
    assert not delta["passed"]
    assert delta["protected_violations"][0]["path"] == "Config/Global/Recommended/user.json"


def test_owned_write_is_addition_and_cleanup_does_not_excuse_protected_file(tmp_path):
    root, recommended = make_root(tmp_path)
    state = tmp_path / "state"
    writer = BuildWriter(state)
    before = snapshot(root)
    writer.write(root, {"id": "157", "alias": "Yasuo"}, {"builds": {"core": [{"items": ["3031", "3153"]}]}})
    after = snapshot(root, [state])
    delta = compare(before, after)
    assert delta["passed"] and len(delta["added"]) == 1
    assert after["files"]["Config/Global/Recommended/!!!haikesi-0.json"]["classification"] == "registered_unchanged_own"
    writer.cleanup(root)
    assert compare(after, snapshot(root, [state]))["passed"]
    (recommended / "user.json").unlink()
    assert not compare(before, snapshot(root, [state]))["passed"]


def test_unregistered_assistant_filename_is_protected(tmp_path):
    root, recommended = make_root(tmp_path)
    own = recommended / "!!!haikesi-0.json"
    own.write_text('{"_haikesi":{"owner":"haikesi.pure.tencent101.v1","schema":1}}')
    before = snapshot(root)
    own.unlink()
    assert not compare(before, snapshot(root))["passed"]
