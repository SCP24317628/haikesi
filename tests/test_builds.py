from __future__ import annotations

import hashlib
import json
import os
from collections import Counter
from pathlib import Path

import pytest

from haikesi import builds
from scripts.shop_audit import snapshot

HERO = {"id": "157", "name": "亚索", "alias": "Yasuo"}
DETAIL = {"builds": {
    "core": [{"items": ["3031", "3153", "6333"], "win": 0.61, "pick": 0.08},
             {"items": ["3031", "3006", "6333"]}],
    "start": [{"items": ["1036", "1036", "2003"]}, {"items": ["1038"]}],
    "shoes": [{"items": ["3006"]}, {"items": ["3111"]}, {"items": ["3111"]}],
    "other": [{"items": ["3072", "6333"]}, {"items": ["3031"]}, {"items": ["3065"]}],
    "full": [{"items": ["3006", "3031", "3153", "6333", "3072", "3026"], "win": 0.583},
             {"items": ["123430", "3006", "3031", "3153", "6333", "6665"]}],
}}


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "游戏目录" / "Game"
    root.mkdir(parents=True)
    (root / "League of Legends.exe").write_bytes(b"test-only executable marker")
    writer = builds.BuildWriter(tmp_path / "state")
    directory = root / "Config" / "Global" / "Recommended"
    return writer, root, directory


def files(directory):
    return {file.name: file.read_bytes() for file in directory.iterdir() if file.is_file()}


def test_creates_actual_game_format_without_invented_builds(setup):
    writer, root, directory = setup
    result = writer.write(root, HERO, DETAIL)
    assert result["status"] == "written" and not result["shop_verified"]
    assert len(result["written"]) == 2
    configs = [json.loads((directory / f"!!!haikesi-{i}.json").read_bytes()) for i in range(2)]
    assert configs[0]["title"] == "海克斯助手·腾讯101·方案1"
    assert configs[0]["championKey"] == "Yasuo"
    assert configs[0]["map"] == "any" and configs[0]["type"] == "custom"
    assert configs[0]["blocks"][0]["items"][0] == {"id": "1036", "count": 2}
    for i, config in enumerate(configs):
        assert "_haikesi" not in config
        start, main, shoes, other = config["blocks"]
        assert [item["id"] for item in main["items"]] == DETAIL["builds"]["full"][i]["items"]
        assert main["type"] == ("亚索 · 推荐成装 · 胜率 58.30%" if i == 0 else "亚索 · 推荐成装")
        assert shoes["items"] == [{"id": "3111", "count": 1}]
        assert other["items"] == [{"id": "3065", "count": 1}]


def test_max_three_and_invalid_combination_rejected():
    detail = {"builds": {"full": [{"items": ["3006", "3031"]}] * 5}}
    configs = builds.build_configs(HERO, detail)
    assert len(configs) == 3
    assert configs[0]["blocks"][0]["type"] == "亚索 · 推荐成装"
    assert builds.build_configs(HERO, {"builds": {"core": [{"items": ["3031", "invalid"]}]}}) == []


def test_never_supplement_short_full_list_with_unrelated_core_combinations():
    detail = {"builds": {"full": DETAIL["builds"]["full"][:1], "core": DETAIL["builds"]["core"]}}
    only, = builds.build_configs(HERO, detail)
    assert [i["id"] for i in only["blocks"][0]["items"]] == detail["builds"]["full"][0]["items"]
    detail["builds"]["full"] = []
    configs = builds.build_configs(HERO, detail)
    assert len(configs) == 2
    assert configs[0]["blocks"][0]["type"] == "亚索 · 推荐核心 · 胜率 61.00%"
    for i, config in enumerate(configs):
        assert [item["id"] for item in config["blocks"][0]["items"]] == detail["builds"]["core"][i]["items"]
        assert builds._has_marker(config, f"!!!haikesi-{i}.json")


@pytest.mark.parametrize("win", [None, True, "0.45", -1, float("nan"), 115])
def test_missing_or_invalid_rate_omitted(win):
    config, = builds.build_configs(HERO, {"builds": {"full": [{"items": ["3006"], "win": win}]}})
    assert config["blocks"][0]["type"] == "亚索 · 推荐成装"


@pytest.mark.parametrize("win,label", [(0., "0.00%"), (-0., "0.00%"), (1., "100.00%")])
def test_valid_rate_boundaries_keep_the_ownership_marker(win, label):
    config, = builds.build_configs(HERO, {"builds": {"full": [{"items": ["3006"], "win": win}]}})
    assert config["blocks"][0]["type"] == f"亚索 · 推荐成装 · 胜率 {label}"
    assert builds._has_marker(config, "!!!haikesi-0.json")


def test_all_173_bundled_heroes_and_519_shop_sets_match_official_rows():
    resources = Path(__file__).resolve().parents[1] / "resources" / "tencent"
    heroes = json.loads((resources / "heroes.json").read_bytes())["data"]
    assert len(heroes) == 173
    for hero_id, hero in heroes.items():
        detail = json.loads((resources / f"hero_{hero_id}.json").read_bytes())["data"]
        data = detail["builds"]
        configs = builds.build_configs(hero, detail)
        assert len(configs) == 3
        for i, config in enumerate(configs):
            filename = f"!!!haikesi-{i}.json"
            assert builds._is_ours(builds._json_bytes(config), filename)
            assert set(config) == {"title", "championKey", "map", "mode", "type", "priority", "sortrank", "blocks"}
            assert config["title"] == f"海克斯助手·腾讯101·方案{i + 1}"
            assert config["championKey"] == hero["alias"]
            assert (config["map"], config["mode"], config["type"]) == ("any", "any", "custom")
            assert config["priority"] is (i == 0)
            assert config["sortrank"] == 999999999 - i
            start, main, shoes, other = config["blocks"]
            for group in config["blocks"]:
                assert set(group) == {"recMath", "minSummonerLevel", "maxSummonerLevel",
                                      "showIfSummonerSpell", "hideIfSummonerSpell", "type", "items"}
            row = data["full"][i]
            assert len(main["items"]) == 6
            assert main["items"] == [{"id": item, "count": 1} for item in row["items"]]
            assert main["type"] == f"{hero['name']} · 推荐成装 · 胜率 {row['win']:.2%}"
            assert {x["id"]: x["count"] for x in start["items"]} == Counter(data["start"][0]["items"])
            seen = set(row["items"])
            for key, group in (("shoes", shoes), ("other", other)):
                official = {r["items"][0] for r in data[key] if len(r["items"]) == 1}
                assert 1 <= len(group["items"]) <= 6
                for entry in group["items"]:
                    assert entry["count"] == 1 and entry["id"] in official - seen
                    seen.add(entry["id"])


def test_repeat_start_is_idempotent_and_hero_switch_removes_surplus(setup):
    writer, root, directory = setup
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    old = files(directory)
    restarted = builds.BuildWriter(writer.state_dir)
    assert restarted.write(root, HERO, DETAIL)["status"] == "unchanged"
    assert files(directory) == old
    detail = {"builds": {"core": [{"items": ["3089", "3157"]}]}}
    changed = restarted.write(root, {"id": "99", "alias": "Lux", "name": "拉克丝"}, detail)
    assert changed["status"] == "written"
    assert len(files(directory)) == 1
    assert json.loads((directory / "!!!haikesi-0.json").read_bytes())["championKey"] == "Lux"
    backup = json.loads(writer._paths(root)[2].read_bytes())
    assert backup["manifest"]["hero_alias"] == "Yasuo"
    assert len(backup["files"]) == 2


def test_user_and_huya_files_preserve_exact_hashes(setup):
    writer, root, directory = setup
    directory.mkdir(parents=True)
    preserved = {"personal-build.json": b'{"title":"user"}', "!!!lolhexguide-0.json": b"huya-original"}
    for name, payload in preserved.items():
        (directory / name).write_bytes(payload)
    hashes = {name: hashlib.sha256(payload).hexdigest() for name, payload in preserved.items()}
    writer.write(root, HERO, DETAIL)
    assert writer.cleanup(root)["status"] == "cleaned"
    assert {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in preserved} == hashes
    assert files(directory) == preserved


def test_manually_changed_own_file_preserved_on_write_and_cleanup(setup):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    edited = directory / "!!!haikesi-0.json"
    document = json.loads(edited.read_bytes())
    document["title"] = "用户修改"
    edited.write_text(json.dumps(document), encoding="utf-8")
    original = edited.read_bytes()
    conflict = writer.write(root, HERO, DETAIL)
    assert conflict["status"] == "conflict" and conflict["conflicts"] == [str(edited)]
    assert edited.read_bytes() == original
    clean = writer.cleanup(root)
    assert clean["status"] == "conflict" and edited.read_bytes() == original
    assert not (directory / "!!!haikesi-1.json").exists()


def test_unregistered_matching_name_never_overwritten_or_deleted(setup):
    writer, root, directory = setup
    directory.mkdir(parents=True)
    path = directory / "!!!haikesi-0.json"
    content = builds._json_bytes(builds.build_configs(HERO, DETAIL)[0])
    path.write_bytes(content)
    assert writer.write(root, HERO, DETAIL)["status"] == "conflict"
    assert writer.cleanup(root)["status"] == "cleaned"
    assert path.read_bytes() == content


def register_existing(setup, config):
    writer, root, directory = setup
    directory.mkdir(parents=True)
    writer.state_dir.mkdir()
    target = directory / "!!!haikesi-0.json"
    content = builds._json_bytes(config)
    target.write_bytes(content)
    manifest = writer._empty(root)
    manifest["files"][target.name] = hashlib.sha256(content).hexdigest()
    writer._paths(root)[0].write_bytes(builds._json_bytes(manifest))
    return target


@pytest.mark.parametrize("action", ["replace", "clean"])
def test_legacy_owned_file_can_be_upgraded_or_removed(setup, action):
    writer, root, directory = setup
    old = builds.build_configs(HERO, DETAIL)[0]
    old["_haikesi"] = {"owner": builds.OWNER, "schema": 1}
    old["blocks"] = [builds._block("官方核心组合", ["3031", "3006", "6333"])]
    target = register_existing(setup, old)
    summary = snapshot(root, [writer.state_dir])["files"][target.relative_to(root).as_posix()]
    assert summary["classification"] == "registered_unchanged_own"
    assert summary["schema_summary"]["assistant_marker"]
    if action == "replace":
        assert writer.write(root, HERO, DETAIL)["status"] == "written"
        assert "_haikesi" not in json.loads(target.read_bytes())
        assert writer.write(root, HERO, DETAIL)["status"] == "unchanged"
    assert writer.cleanup(root)["status"] == "cleaned"
    assert not files(directory)


@pytest.mark.parametrize("change", ["title", "sortrank", "group", "slot", "foreign_owner"])
def test_manifest_and_hash_alone_cannot_authorize_replacement_or_removal(setup, change):
    writer, root, directory = setup
    config = builds.build_configs(HERO, DETAIL)[int(change == "slot")]
    if change == "title":
        config["title"] = "用户配装"
    elif change == "sortrank":
        config["sortrank"] -= 1
    elif change == "group":
        config["blocks"][1]["type"] = "个人推荐成装"
    elif change == "foreign_owner":
        config["_haikesi"] = {"owner": "another", "schema": 1}
    target = register_existing(setup, config)
    before = files(directory)
    summary = snapshot(root, [writer.state_dir])["files"][target.relative_to(root).as_posix()]
    assert summary["classification"] == "protected_existing"
    assert not summary["schema_summary"]["assistant_marker"]
    assert writer.write(root, HERO, DETAIL)["status"] == "conflict"
    assert writer.cleanup(root)["status"] == "conflict"
    assert files(directory) == before


def test_changed_build_with_intact_markers_remains_protected(setup):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    target = directory / "!!!haikesi-0.json"
    modified = json.loads(target.read_bytes())
    modified["blocks"][1]["items"][0]["id"] = "9999"
    target.write_bytes(builds._json_bytes(modified))
    summary = snapshot(root, [writer.state_dir])["files"][target.relative_to(root).as_posix()]
    assert summary["schema_summary"]["assistant_marker"]
    assert summary["classification"] == "protected_existing"
    assert writer.write(root, HERO, DETAIL)["status"] == "conflict"
    assert writer.cleanup(root)["status"] == "conflict"
    assert json.loads(target.read_bytes()) == modified


@pytest.mark.parametrize("drop", ["file", "manifest"])
def test_readback_detects_silent_write_loss_before_success(setup, monkeypatch, drop):
    writer, root, directory = setup
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    before = files(directory)
    manifest, journal, _ = writer._paths(root)
    before_manifest = manifest.read_bytes()
    lost = directory / "!!!haikesi-1.json" if drop == "file" else manifest
    real_write = builds._atomic_bytes

    def skip_write(path, data):
        if path != lost:
            real_write(path, data)

    monkeypatch.setattr(builds, "_atomic_bytes", skip_write)
    result = writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    assert result["status"] == "error" and "读回校验失败" in result["message"]
    assert files(directory) == before
    assert not journal.exists() and manifest.read_bytes() == before_manifest


def test_write_failure_rolls_back_previous_complete_set(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    original = files(directory)
    original_manifest = writer._paths(root)[0].read_bytes()
    real_replace = writer._replace_target
    calls = 0
    def fail_second(target, payload):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise PermissionError("simulated read-only")
        real_replace(target, payload)
    monkeypatch.setattr(writer, "_replace_target", fail_second)
    result = writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    assert result["status"] == "error"
    assert files(directory) == original
    assert writer._paths(root)[0].read_bytes() == original_manifest
    assert not writer._paths(root)[1].exists()


def test_initial_write_failure_leaves_no_partially_installed_scheme(setup, monkeypatch):
    writer, root, directory = setup
    real_replace = writer._replace_target
    calls = 0
    def fail_second(target, payload):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk full")
        real_replace(target, payload)
    monkeypatch.setattr(writer, "_replace_target", fail_second)
    assert writer.write(root, HERO, DETAIL)["status"] == "error"
    assert files(directory) == {}


def test_process_crash_is_recovered_on_next_start(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    previous = files(directory)
    real_replace = writer._replace_target
    def crash_after_first(target, payload):
        real_replace(target, payload)
        raise SystemExit("simulated process crash")
    monkeypatch.setattr(writer, "_replace_target", crash_after_first)
    with pytest.raises(SystemExit):
        writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    assert writer._paths(root)[1].exists()
    recovered = builds.BuildWriter(writer.state_dir)
    assert recovered.write(root, HERO, DETAIL)["status"] == "unchanged"
    assert files(directory) == previous
    assert not writer._paths(root)[1].exists()


def test_post_crash_user_edit_not_rolled_back(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    real_replace = writer._replace_target
    def crash(target, payload):
        real_replace(target, payload)
        raise SystemExit()
    monkeypatch.setattr(writer, "_replace_target", crash)
    with pytest.raises(SystemExit):
        writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    path = directory / "!!!haikesi-0.json"
    path.write_bytes(b"user modification after crash")
    result = builds.BuildWriter(writer.state_dir).cleanup(root)
    assert result["status"] == "error"
    assert path.read_bytes() == b"user modification after crash"


def test_missing_owned_file_can_be_recreated(setup):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    (directory / "!!!haikesi-0.json").unlink()
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    assert len(files(directory)) == 2


def test_no_data_does_not_create_game_configuration(setup):
    writer, root, directory = setup
    assert writer.write(root, HERO, {"builds": {}})["status"] == "no_data"
    assert not directory.exists()


def test_invalid_paths_and_alias_rejected(setup):
    writer, root, directory = setup
    assert writer.write(root.parent, {"id": "1", "alias": "../evil"}, DETAIL)["status"] == "error"
    assert writer.write(Path("relative"), HERO, DETAIL)["status"] == "error"
    assert writer.write(root / ".." / "Game", HERO, DETAIL)["status"] == "error"
    assert writer.write(root.parent / "unknown", HERO, DETAIL)["status"] == "error"
    assert not directory.exists()


def test_corrupt_or_malicious_manifest_never_deletes_other_files(setup):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    original = files(directory)
    manifest_path = writer._paths(root)[0]
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"]["../../user.json"] = "a" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert writer.cleanup(root)["status"] == "error"
    assert files(directory) == original


def test_symlink_or_junction_target_rejected(setup, tmp_path):
    writer, root, directory = setup
    outside = tmp_path / "outside"
    outside.mkdir()
    config = root / "Config"
    try:
        config.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        # Directory junctions also set FILE_ATTRIBUTE_REPARSE_POINT, without
        # requiring Developer Mode or elevated privileges on Windows.
        import _winapi
        _winapi.CreateJunction(str(outside), str(config))
        assert config.is_junction()
    assert writer.write(root, HERO, DETAIL)["status"] == "error"
    assert list(outside.iterdir()) == []


def test_windows_reparse_attribute_rejected_without_link_creation(setup, monkeypatch):
    writer, root, directory = setup
    directory.mkdir(parents=True)
    real_lstat = Path.lstat
    def lstat(path):
        value = real_lstat(path)
        if path == root / "Config":
            class ReparseDirectory:
                st_mode = value.st_mode
                st_file_attributes = 0x400
            return ReparseDirectory()
        return value
    monkeypatch.setattr(Path, "lstat", lstat)
    assert writer.write(root, HERO, DETAIL)["status"] == "error"
    assert files(directory) == {}


def test_journal_cannot_target_unregistered_path(setup):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    original = files(directory)
    manifest_path, journal_path, _ = writer._paths(root)
    manifest = json.loads(manifest_path.read_bytes())
    journal = {"owner": builds.OWNER, "game_root": str(root), "before": manifest, "after": manifest,
               "operations": [{"name": "../../user.txt", "before": None, "after": None}]}
    journal_path.write_text(json.dumps(journal), encoding="utf-8")
    assert writer.cleanup(root)["status"] == "error"
    assert files(directory) == original


def test_interrupted_recreation_of_missing_owned_file_can_recover(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    missing = directory / "!!!haikesi-0.json"
    missing.unlink()
    real_replace = writer._replace_target
    def crash(target, payload):
        real_replace(target, payload)
        raise SystemExit()
    monkeypatch.setattr(writer, "_replace_target", crash)
    with pytest.raises(SystemExit):
        writer.write(root, HERO, DETAIL)
    recovered = builds.BuildWriter(writer.state_dir)
    assert recovered.write(root, HERO, DETAIL)["status"] == "written"
    assert missing.exists()


def test_commit_record_recovers_crash_after_manifest_write(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    real_unlink = Path.unlink
    journal_path = writer._paths(root)[1]
    def crash(path, *args, **kwargs):
        if path == journal_path:
            raise SystemExit()
        return real_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", crash)
    with pytest.raises(SystemExit):
        writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    monkeypatch.setattr(Path, "unlink", real_unlink)
    expected = files(directory)
    result = builds.BuildWriter(writer.state_dir).write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    assert result["status"] == "unchanged" and files(directory) == expected
    assert not journal_path.exists()


def test_read_only_destination_reports_error_and_keeps_old_files(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    original = files(directory)
    monkeypatch.setattr(writer, "_replace_target", lambda *_: (_ for _ in ()).throw(PermissionError()))
    assert writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)["status"] == "error"
    assert files(directory) == original


def test_no_valid_full_row_falls_back_to_official_core():
    detail = {"builds": {"full": [{"items": ["broken"]}], "core": DETAIL["builds"]["core"]}}
    configs = builds.build_configs(HERO, detail)
    assert len(configs) == 2
    assert configs[0]["blocks"][0]["type"] == "亚索 · 推荐核心 · 胜率 61.00%"


@pytest.mark.parametrize("new_hero", [{"id": "99", "alias": "Lux"}, {"id": "99"}])
def test_missing_new_hero_data_clears_only_previous_owned_sets(setup, new_hero):
    writer, root, directory = setup
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    original = files(directory)
    assert writer.write(root, HERO, {})["status"] == "no_data"
    assert files(directory) == original
    (directory / "custom.json").write_bytes(b"user")
    empty = writer.write(root, new_hero, {})
    assert empty["status"] == "no_data" and len(empty["removed"]) == 2
    assert files(directory) == {"custom.json": b"user"}


def test_missing_new_hero_data_never_cleans_edited_sets(setup):
    writer, root, directory = setup
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    (directory / "!!!haikesi-0.json").write_bytes(b"my-edits")
    result = writer.write(root, {"id": "99"}, {})
    assert result["status"] == "conflict"
    assert files(directory) == {"!!!haikesi-0.json": b"my-edits"}


@pytest.mark.parametrize("drop", ["journal", "backup"])
def test_lost_transaction_record_never_commits_new_set(setup, monkeypatch, drop):
    writer, root, directory = setup
    assert writer.write(root, HERO, DETAIL)["status"] == "written"
    original = files(directory)
    manifest, journal, backup = writer._paths(root)
    previous = manifest.read_bytes()
    real_write = builds._atomic_bytes
    def skip_write(path, data):
        if path != (journal if drop == "journal" else backup):
            real_write(path, data)
    monkeypatch.setattr(builds, "_atomic_bytes", skip_write)
    result = writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    assert result["status"] == "error"
    assert files(directory) == original and manifest.read_bytes() == previous
    assert not journal.exists()


@pytest.mark.parametrize("problem", ["intervening_manifest", "truncated_journal", "missing_operation"])
def test_refuse_inconsistent_recovery_before_touching_any_item(setup, monkeypatch, problem):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    real_replace = writer._replace_target
    def crash(target, payload):
        real_replace(target, payload)
        if target.name.endswith("1.json"):
            raise SystemExit()
    monkeypatch.setattr(writer, "_replace_target", crash)
    with pytest.raises(SystemExit):
        writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    manifest, journal, _ = writer._paths(root)
    if problem == "intervening_manifest":
        other = dict(json.loads(manifest.read_bytes()), revision="different")
        manifest.write_bytes(builds._json_bytes(other))
    else:
        record = json.loads(journal.read_bytes())
        if problem == "missing_operation":
            del record["operations"][0]
        else:
            del record["operations"][0]["before"]
        journal.write_bytes(builds._json_bytes(record))
    captured = files(directory), manifest.read_bytes(), journal.read_bytes()
    result = builds.BuildWriter(writer.state_dir).write(root, HERO, DETAIL)
    assert result["status"] == "error"
    assert (files(directory), manifest.read_bytes(), journal.read_bytes()) == captured


def test_recovery_keeps_journal_if_restoring_item_silently_failed(setup, monkeypatch):
    writer, root, directory = setup
    writer.write(root, HERO, DETAIL)
    original = files(directory)
    real_replace = writer._replace_target
    def crash(target, payload):
        real_replace(target, payload)
        raise SystemExit()
    monkeypatch.setattr(writer, "_replace_target", crash)
    with pytest.raises(SystemExit):
        writer.write(root, {"id": "99", "alias": "Lux"}, DETAIL)
    journal = writer._paths(root)[1]
    retry = builds.BuildWriter(writer.state_dir)
    real_write = builds._atomic_bytes
    def damaged_write(path, data):
        if path.parent != directory:
            real_write(path, data)
    with monkeypatch.context() as context:
        context.setattr(builds, "_atomic_bytes", damaged_write)
        assert retry.write(root, HERO, DETAIL)["status"] == "error"
    assert journal.exists()
    assert retry.write(root, HERO, DETAIL)["status"] == "unchanged"
    assert files(directory) == original
    assert not journal.exists()
