"""Transactional, ownership-checked League shop item sets.

Only files named in our local manifest, carrying our marker and matching the
recorded SHA-256 may be replaced or deleted.  Shop visibility is never inferred
from a successful filesystem write.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import stat
import threading
import uuid
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

OWNER = "haikesi.pure.tencent101.v1"
PREFIX = "!!!haikesi-"
_FILENAME = re.compile(r"!!!haikesi-([0-2])\.json\Z")
_TITLE = "海克斯助手·腾讯101·方案"
_SORT_RANK = 999999999
_START = "推荐出门装"
_MAIN_GROUP = re.compile(r".+ · (?:推荐成装|推荐核心)(?: · 胜率 (?:100\.00|\d{1,2}\.\d{2})%)?")
_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9]{0,49}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")


class BuildError(ValueError):
    pass


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _check_path(path: Path) -> Path:
    """Reject path traversal and all symlink/junction ancestors before resolve."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or str(path).startswith("\\\\"):
        raise BuildError("请提供本机游戏目录的绝对路径")
    for part in [*reversed(path.parents), path]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise BuildError("配装路径包含链接或目录联接，已停止写入")
    return path.resolve()


def _game_directory(path: Path) -> Path:
    root = _check_path(path)
    if root.name.lower() == "leagueclient":
        root = _check_path(root.parent / "Game")
    elif not (root / "League of Legends.exe").is_file() and (root / "Game").is_dir():
        root = _check_path(root / "Game")
    executable = _check_path(root / "League of Legends.exe")
    if not root.is_dir() or not executable.is_file():
        raise BuildError("未找到包含 League of Legends.exe 的游戏目录")
    return root


def _recommended(root: Path, create: bool = False) -> Path:
    current = root
    for name in ("Config", "Global", "Recommended"):
        current = _check_path(current / name)
        if create:
            current.mkdir(exist_ok=True)
        if current.exists() and not current.is_dir():
            raise BuildError("游戏配装路径不是目录")
    current.relative_to(root)
    return current


def _read_file(path: Path) -> bytes | None:
    _check_path(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise BuildError("配装文件类型或大小异常")
    return path.read_bytes()


def _atomic_bytes(path: Path, data: bytes) -> None:
    _check_path(path)
    temporary = path.with_name(path.name + f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _check_path(path)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _has_marker(content: dict, name: str) -> bool:
    """A format marker never substitutes for the external manifest and hash."""
    match = _FILENAME.fullmatch(name)
    if not match or not isinstance(content, dict):
        return False
    if "_haikesi" in content:  # Previously installed sets and uncommitted journals.
        return content["_haikesi"] == {"owner": OWNER, "schema": 1}
    index = int(match[1])
    if (content.get("title") != f"{_TITLE}{index + 1}" or type(content.get("sortrank")) is not int
            or content["sortrank"] != _SORT_RANK - index):
        return False
    blocks = content.get("blocks")
    if not isinstance(blocks, list) or not blocks or not isinstance(blocks[0], dict):
        return False
    main = 1 if blocks[0].get("type") == _START else 0
    if len(blocks) <= main or not isinstance(blocks[main], dict):
        return False
    label = blocks[main].get("type")
    return isinstance(label, str) and _MAIN_GROUP.fullmatch(label) is not None


def _is_ours(data: bytes, name: str) -> bool:
    try:
        return _has_marker(json.loads(data), name)
    except (ValueError, UnicodeError):
        return False


def _rows(value) -> list[tuple[list[str], float | None]]:
    result = []
    if not isinstance(value, list):
        return result
    for row in value:
        if not isinstance(row, dict) or not isinstance(row.get("items"), list):
            continue
        items = row["items"]
        if not items or len(items) > 30:
            continue
        if any(isinstance(item, bool) or not re.fullmatch(r"[1-9]\d{0,7}", str(item)) for item in items):
            continue
        win = row.get("win")
        if type(win) not in (int, float) or not 0 <= win <= 1:
            win = None
        result.append(([str(item) for item in items], win))
    return result


def _block(title: str, items: list[str]) -> dict:
    return {
        "recMath": False, "minSummonerLevel": -1, "maxSummonerLevel": -1,
        "showIfSummonerSpell": "", "hideIfSummonerSpell": "", "type": title,
        "items": [{"id": item, "count": count} for item, count in Counter(items).items()],
    }


def build_configs(hero: dict, detail: dict) -> list[dict]:
    alias = str(hero.get("alias") or "")
    if not _ALIAS.fullmatch(alias):
        raise BuildError("英雄的官方英文标识缺失或无效")
    builds = detail.get("builds")
    if not isinstance(builds, dict):
        return []
    # Match the desktop's first three official full combinations in source
    # order. A core row at the same index is an independent statistic.
    full = _rows(builds.get("full"))
    primary = full or _rows(builds.get("core"))
    label = "推荐成装" if full else "推荐核心"
    name = " ".join(str(hero.get("name") or "").split()) or alias
    starts = _rows(builds.get("start"))
    alternatives = [("备选鞋子", _rows(builds.get("shoes"))), ("其他备选", _rows(builds.get("other")))]
    configs = []
    for index, (items, win) in enumerate(primary[:3]):
        blocks = []
        if starts:
            blocks.append(_block(_START, starts[0][0]))
        title = f"{name} · {label}"
        if win is not None:
            title += f" · 胜率 {win:z.2%}"
        blocks.append(_block(title, items))
        shown = set(items)
        for group, rows in alternatives:
            choices = []
            for row, _ in rows:
                if len(row) == 1 and row[0] not in shown:
                    choices.append(row[0])
                    shown.add(row[0])
                    if len(choices) == 6:
                        break
            if choices:
                blocks.append(_block(group, choices))
        configs.append({
            "title": f"{_TITLE}{index + 1}", "championKey": alias,
            "map": "any", "mode": "any", "type": "custom", "priority": index == 0,
            "sortrank": _SORT_RANK - index, "blocks": blocks,
        })
    return configs


def _result(status: str, written=None, conflicts=None, message="", **extra) -> dict:
    return {"status": status, "written": written or [], "conflicts": conflicts or [],
            "message": message, "shop_verified": False, **extra}


class BuildWriter:
    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self._mutex = threading.Lock()

    @contextmanager
    def _locked(self):
        with self._mutex:
            directory = _check_path(self.state_dir)
            directory.mkdir(parents=True, exist_ok=True)
            lock = _check_path(directory / "builds.lock")
            with lock.open("a+b") as handle:
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise BuildError("另一个助手实例正在更新配装") from None
                try:
                    yield
                finally:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _paths(self, root: Path) -> tuple[Path, Path, Path]:
        identity = _digest(os.path.normcase(str(root)).encode("utf-8"))[:20]
        return tuple(self.state_dir / f"builds-{identity}.{suffix}.json"
                     for suffix in ("manifest", "journal", "backup"))

    def _empty(self, root: Path) -> dict:
        return {"schema": 1, "owner": OWNER, "game_root": str(root), "files": {}}

    def _manifest(self, path: Path, root: Path) -> dict:
        raw = _read_file(path)
        if raw is None:
            return self._empty(root)
        try:
            value = json.loads(raw)
            self._validate_manifest(value, root)
            return value
        except (ValueError, TypeError, KeyError):
            raise BuildError("配装所有权清单损坏；已保留全部现有文件") from None

    def _validate_manifest(self, value: dict, root: Path) -> None:
        if (not isinstance(value, dict) or value.get("owner") != OWNER or value.get("schema") != 1
                or value.get("game_root") != str(root) or not isinstance(value.get("files"), dict)):
            raise BuildError("配装所有权清单无效")
        for name, digest in value["files"].items():
            if not _FILENAME.fullmatch(name) or not isinstance(digest, str) or not _HASH.fullmatch(digest):
                raise BuildError("配装清单包含无效文件")

    def _recover(self, root: Path, directory: Path) -> None:
        manifest_path, journal_path, _ = self._paths(root)
        raw = _read_file(journal_path)
        if raw is None:
            return
        try:
            journal = json.loads(raw)
            before, after = journal["before"], journal["after"]
            self._validate_manifest(before, root)
            self._validate_manifest(after, root)
            if journal.get("owner") != OWNER or journal.get("game_root") != str(root):
                raise BuildError("配装恢复日志无效")
            operations = journal["operations"]
            if not isinstance(operations, list):
                raise BuildError("配装恢复日志无效")
            seen = set()
            for operation in operations:
                if (not isinstance(operation, dict) or not _FILENAME.fullmatch(operation.get("name", ""))
                        or operation["name"] in seen or not {"before", "after"} <= operation.keys()):
                    raise BuildError("配装恢复日志包含无效路径")
                name = operation["name"]
                seen.add(name)
                for side, reference in (("before", before), ("after", after)):
                    payload = operation[side]
                    if payload is not None:
                        content = base64.b64decode(payload, validate=True)
                        if not _is_ours(content, name) or _digest(content) != reference["files"].get(name):
                            raise BuildError("配装恢复日志校验失败")
                    elif side == "after" and name in reference["files"]:
                        raise BuildError("配装恢复日志不完整")
            # Every added/replaced file needs rollback data. A removal can
            # omit its operation only if the old file was already absent.
            for name in (before["files"].keys() | after["files"].keys()) - seen:
                if before["files"].get(name) != after["files"].get(name):
                    if name in after["files"] or _read_file(directory / name) is not None:
                        raise BuildError("配装恢复日志缺少变更记录")
            current_manifest = _read_file(manifest_path)
            # The manifest is the transaction's commit record.
            if current_manifest is not None and _digest(current_manifest) == _digest(_json_bytes(after)):
                journal_path.unlink()
                return
            # A stale journal must never replace a newer ownership record.
            if self._manifest(manifest_path, root) != before:
                raise BuildError("配装清单与恢复日志不一致，已停止恢复")
            conflicts = []
            for operation in reversed(operations):
                target = _check_path(directory / operation["name"])
                current = _read_file(target)
                previous = base64.b64decode(operation["before"]) if operation["before"] is not None else None
                following = base64.b64decode(operation["after"]) if operation["after"] is not None else None
                if current == previous:
                    continue
                if current != following:
                    conflicts.append(operation["name"])
                    continue
                if previous is None:
                    if target.exists():
                        target.unlink()
                else:
                    _atomic_bytes(target, previous)
                if _read_file(target) != previous:
                    raise BuildError("恢复配装读回校验失败，已保留恢复日志")
            if conflicts:
                raise BuildError("中断恢复发现用户修改，文件已保留；需先处理冲突")
            # The commit record still equals 'before'. Do not rewrite it:
            # a failed initial install should leave no new ownership claim.
            journal_path.unlink()
        except BuildError:
            raise
        except (KeyError, TypeError, ValueError, UnicodeError):
            raise BuildError("配装恢复日志异常；现有文件已保留") from None

    def _replace_target(self, target: Path, content: bytes | None) -> None:
        if content is None:
            if target.exists():
                target.unlink()
        else:
            _atomic_bytes(target, content)

    def _transaction(self, root: Path, directory: Path, before: dict, after: dict,
                     changes: dict[str, tuple[bytes | None, bytes | None]]) -> None:
        manifest_path, journal_path, backup_path = self._paths(root)
        after = dict(after, revision=uuid.uuid4().hex)
        encode = lambda payload: base64.b64encode(payload).decode("ascii") if payload is not None else None
        journal = {"owner": OWNER, "game_root": str(root), "before": before, "after": after,
                   "operations": [{"name": name, "before": encode(old), "after": encode(new)}
                                  for name, (old, new) in changes.items()]}
        journal_bytes = _json_bytes(journal)
        _atomic_bytes(journal_path, journal_bytes)
        if _read_file(journal_path) != journal_bytes:
            raise BuildError("商店配装恢复日志读回校验失败")
        try:
            for name, (old, new) in changes.items():
                target = _check_path(directory / name)
                if _read_file(target) != old:
                    raise BuildError("写入期间检测到文件变化，已停止替换")
                self._replace_target(target, new)
            # Verify the batch before committing. A dropped write is recoverable
            # here, and any concurrent user edit remains protected by _recover.
            for name, (_, new) in changes.items():
                if _read_file(directory / name) != new:
                    raise BuildError("商店配装文件读回校验失败")
            backup_bytes = _json_bytes({"owner": OWNER, "game_root": str(root), "manifest": before,
                                        "files": {name: encode(old) for name, (old, _) in changes.items() if old is not None}})
            _atomic_bytes(backup_path, backup_bytes)
            if _read_file(backup_path) != backup_bytes:
                raise BuildError("商店配装备份读回校验失败")
            manifest_bytes = _json_bytes(after)
            _atomic_bytes(manifest_path, manifest_bytes)
            if _read_file(manifest_path) != manifest_bytes:
                raise BuildError("商店配装清单读回校验失败")
            journal_path.unlink()
        except Exception:
            self._recover(root, directory)
            raise

    def write(self, game_root: Path, hero: dict, detail: dict) -> dict:
        try:
            hero_id = str(hero.get("id") or "")
            confirmed = bool(re.fullmatch(r"[1-9][0-9]{0,9}", hero_id))
            # An identified new champion may not yet be in the local dictionary.
            configs = [] if confirmed and not hero.get("alias") and not detail else build_configs(hero, detail)
            with self._locked():
                root = _game_directory(game_root)
                directory = _recommended(root, create=bool(configs))
                self._recover(root, directory)
                manifest_path, _, _ = self._paths(root)
                before = self._manifest(manifest_path, root)
                if not configs:
                    # Preserve usable sets if the same champion temporarily lacks data.
                    if confirmed and before.get("hero_id") and before["hero_id"] != hero_id and before["files"]:
                        cleanup = self._cleanup_locked(root, directory, before)
                        if cleanup["status"] == "conflict":
                            return cleanup
                        return _result("no_data", removed=cleanup["removed"],
                                       message="当前英雄暂无腾讯配装，已清理上一英雄的自有方案")
                    return _result("no_data", removed=[], message="暂无可写入的腾讯官方配装数据")
                desired = {f"{PREFIX}{index}.json": _json_bytes(config) for index, config in enumerate(configs)}
                conflicts, changes = [], {}
                for name in sorted(before["files"].keys() | desired.keys()):
                    current = _read_file(directory / name)
                    recorded = before["files"].get(name)
                    if current is not None and (recorded != _digest(current) or not _is_ours(current, name)):
                        conflicts.append(str(directory / name))
                        continue
                    replacement = desired.get(name)
                    if current != replacement:
                        changes[name] = current, replacement
                if conflicts:
                    return _result("conflict", conflicts=conflicts,
                                   message="发现用户修改或未登记的同名文件；本次配装未替换")
                written = [str(directory / name) for name in desired]
                after = self._empty(root)
                after.update(hero_id=hero_id, hero_alias=hero["alias"],
                             files={name: _digest(content) for name, content in desired.items()})
                if not changes and {key: value for key, value in before.items() if key != "revision"} == after:
                    return _result("unchanged", written=written, message="配装文件已就绪；商店显示仍待游戏内验证")
                self._transaction(root, directory, before, after, changes)
                return _result("written", written=written, message="配装文件已写入并校验，商店显示仍待游戏内验证")
        except (OSError, BuildError, ValueError, TypeError, KeyError) as error:
            message = str(error) if isinstance(error, BuildError) else "配装写入失败；请检查目录权限和磁盘空间"
            return _result("error", message=message)

    def cleanup(self, game_root: Path) -> dict:
        try:
            with self._locked():
                root = _game_directory(game_root)
                directory = _recommended(root)
                self._recover(root, directory)
                manifest_path, _, _ = self._paths(root)
                before = self._manifest(manifest_path, root)
                return self._cleanup_locked(root, directory, before)
        except (OSError, BuildError, ValueError, TypeError, KeyError) as error:
            message = str(error) if isinstance(error, BuildError) else "配装清理失败；现有文件已保留"
            return _result("error", message=message)

    def _cleanup_locked(self, root: Path, directory: Path, before: dict) -> dict:
        after = dict(before, files=dict(before["files"]))
        changes, conflicts, removed = {}, [], []
        for name, recorded in before["files"].items():
            target = directory / name
            current = _read_file(target)
            if current is None:
                after["files"].pop(name)
            elif _digest(current) == recorded and _is_ours(current, name):
                changes[name] = current, None
                after["files"].pop(name)
                removed.append(str(target))
            else:
                conflicts.append(str(target))
        if before != after:
            self._transaction(root, directory, before, after, changes)
        return _result("conflict" if conflicts else "cleaned", conflicts=conflicts, removed=removed,
                       message="用户修改过的配装已保留" if conflicts else "自有配装已安全清理")
