"""Read-only game shop configuration snapshots and before/after hash comparison.

Only the requested report path is written. This tool never changes the game,
item sets, ownership manifests, LCU state or application settings.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from haikesi.builds import OWNER, PREFIX, BuildWriter, _check_path, _game_directory, _has_marker


def fingerprint(path: Path) -> dict:
    _check_path(path)
    before = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError("File changed during snapshot; repeat after writer is idle")
    return {"sha256": digest.hexdigest(), "bytes": after.st_size, "mtime_ns": after.st_mtime_ns}


def _walk(directory: Path, errors: list[str]):
    if not directory.exists():
        return
    _check_path(directory)
    for entry in directory.iterdir():
        try:
            _check_path(entry)
            if entry.is_dir():
                yield from _walk(entry, errors)
            elif entry.is_file():
                yield entry
        except (OSError, ValueError):
            errors.append(str(entry))


def snapshot(game_root: Path, state_dirs: list[Path] | None = None) -> dict:
    root = _game_directory(game_root)
    report = {"schema": 1, "game_root": str(root), "captured_at": datetime.now(timezone.utc).isoformat(),
              "read_only": True, "shop_visibility_verified": False, "files": {}, "manifests": [], "errors": []}
    registered = {}
    for directory in state_dirs or []:
        directory = _check_path(directory)
        writer = BuildWriter(directory)
        for manifest in directory.glob("builds-*.manifest.json"):
            try:
                _check_path(manifest)
                contents = json.loads(manifest.read_text(encoding="utf-8"))
                valid = (manifest == writer._paths(root)[0] and contents.get("owner") == OWNER and contents.get("schema") == 1
                         and contents.get("game_root") == str(root) and isinstance(contents.get("files"), dict))
                if valid:
                    writer._validate_manifest(contents, root)
                    registered.update(contents["files"])
                report["manifests"].append({"path": str(manifest), **fingerprint(manifest),
                                            "matches_game": valid, "registered_files": sorted(contents.get("files", {})) if valid else []})
            except (OSError, ValueError, TypeError, AttributeError):
                report["errors"].append(str(manifest))
    config = root / "Config"
    paths = list(_walk(config / "Global" / "Recommended", report["errors"]))
    paths += list(_walk(config / "Champions", report["errors"]))
    item_sets = config / "ItemSets.json"
    if item_sets.is_file():
        paths.append(item_sets)
    for path in sorted(set(paths)):
        try:
            relative = path.relative_to(root).as_posix()
            row = fingerprint(path)
            row["classification"] = "protected_existing"
            row["assistant_prefix"] = path.name.startswith(PREFIX)
            if path.parent == config / "Global" / "Recommended" and path.suffix.lower() == ".json":
                try:
                    contents = json.loads(path.read_text(encoding="utf-8"))
                    row["schema_summary"] = {"keys": sorted(contents), "championKey": contents.get("championKey"),
                                             "map": contents.get("map"), "mode": contents.get("mode"),
                                             "blocks": len(contents.get("blocks", [])),
                                             "assistant_marker": _has_marker(contents, path.name)}
                    if row["schema_summary"]["assistant_marker"] and registered.get(path.name) == row["sha256"]:
                        row["classification"] = "registered_unchanged_own"
                except (ValueError, TypeError, AttributeError):
                    row["schema_summary"] = {"valid_json_object": False}
            report["files"][relative] = row
        except (OSError, ValueError):
            report["errors"].append(str(path))
    return report


def compare(before: dict, after: dict) -> dict:
    if before.get("schema") != 1 or after.get("schema") != 1 or before.get("game_root") != after.get("game_root"):
        raise ValueError("Snapshots must use the same validated game directory")
    changes = {"added": [], "removed": [], "changed": [], "unchanged": [], "protected_violations": []}
    for name in sorted(before["files"].keys() | after["files"].keys()):
        old, new = before["files"].get(name), after["files"].get(name)
        action = "added" if old is None else "removed" if new is None else "changed" if old["sha256"] != new["sha256"] else "unchanged"
        changes[action].append(name)
        if old and old.get("classification") != "registered_unchanged_own" and action in {"removed", "changed"}:
            changes["protected_violations"].append({"path": name, "change": action,
                                                    "before_sha256": old["sha256"], "after_sha256": new["sha256"] if new else None})
    return {"schema": 1, "game_root": before["game_root"], "before": before["captured_at"], "after": after["captured_at"],
            **changes, "protected_files_unchanged": not changes["protected_violations"],
            "snapshot_errors": before.get("errors", []) + after.get("errors", []),
            "passed": not changes["protected_violations"] and not before.get("errors") and not after.get("errors"),
            "shop_visibility_verified": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game-root", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--comparison", type=Path)
    args = parser.parse_args()
    result = snapshot(args.game_root, args.state_dir)
    output = args.output.resolve()
    if output.is_relative_to(Path(result["game_root"])):
        raise SystemExit("Report output must be outside the game installation")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.baseline:
        delta = compare(json.loads(args.baseline.read_text(encoding="utf-8")), result)
        if args.comparison:
            destination = args.comparison.resolve()
            if destination.is_relative_to(Path(result["game_root"])):
                raise SystemExit("Comparison output must be outside the game installation")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(delta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(delta, ensure_ascii=False))
        raise SystemExit(0 if delta["passed"] else 1)
    print(json.dumps({"read_only": True, "files": len(result["files"]), "manifests": len(result["manifests"]),
                      "errors": result["errors"], "output": str(output)}, ensure_ascii=False))
    raise SystemExit(0 if not result["errors"] else 1)
