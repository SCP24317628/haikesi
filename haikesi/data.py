"""Tencent 101 data, offline storage and a strictly allowlisted HTTPS updater.

All rates are fractions, never counts.  Unknown fields remain ``None``.
No dependency on AramHex runtime code, statistics, overrides or cloud services.
"""
from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import html
import http.client
import json
import math
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

SOURCE = "腾讯101"
# Internal performance target only. It is not shown to users and never cancels
# a slow connection, which must finish and publish each verified hero snapshot.
UPDATE_BUDGET = 15.0
UPDATE_WORKERS = 8
UPDATE_REQUEST_INTERVAL = .07
GTIMG = "https://game.gtimg.cn/images/lol/act/img"
ODP = "https://mlol.qt.qq.com/go/battle_info/odp_proxy"
REFERER = "https://101.qq.com/"
URLS = {
    "heroes": GTIMG + "/js/heroList/hero_list.js",
    "augments": GTIMG + "/js/kiwi/kiwi_augments.json",
    "items": GTIMG + "/js/items/items.js",
    "augment_rank": ODP + "/fuwen_aram_rune_rank_v2?augmentid_level=255",
}
API_PATHS = {
    "/go/battle_info/odp_proxy/fuwen_aram_rune_rank_v2",
    "/go/battle_info/odp_proxy/fuwen_aram_hero_rank_v2",
    "/go/battle_info/odp_proxy/fuwen_hero_rank",
    "/go/database/versionlist",
}
RARITY = {"kSilver": "silver", "kGold": "gold", "kPrismatic": "prismatic"}
SKILL_KEYS = {"1": "Q", "2": "W", "3": "E", "4": "R"}
# The 16.23 Tencent catalog omits these transformed Tear items. Names and
# specialRecipe IDs are from the 16.23 zh_cn/v1/items.json client data.
TEAR_UPGRADES = {"2530": ("2526", "歌之权冠"), "3121": ("3119", "末日寒冬"),
                 "3042": ("3004", "魔切"), "3040": ("3003", "炽天使之拥")}
_KEY = re.compile(r"(?:heroes|augments|items|hero_rank|augment_rank|hero_[1-9]\d*)\Z")


class DataError(ValueError):
    pass


class RateLimited(DataError):
    """Tencent explicitly asked the caller to stop issuing requests."""


class Cancelled(Exception):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _date(value) -> str | None:
    if value in (None, ""):
        return None
    text = str(value)
    try:
        return datetime.strptime(text, "%Y%m%d" if len(text) == 8 else "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise DataError("无效的官方统计日期") from exc


def _id(value) -> str:
    text = str(value).strip()
    if not re.fullmatch(r"[1-9]\d{0,9}", text):
        raise DataError("无效的数据 ID")
    return text


def _integer(value) -> int | None:
    if value in (None, "", "-", "--"):
        return None
    if isinstance(value, bool):
        raise DataError("排名字段不能是布尔值")
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise DataError("无效的整数字段") from exc
    if not math.isfinite(number) or number < 0 or not number.is_integer():
        raise DataError("无效的整数字段")
    return int(number)


def _rank(value) -> int | None:
    n = _integer(value)
    return n if n and n > 0 else None


def rate(value, divisor: int = 1) -> float | None:
    """Validate an official fraction or basis-point value, preserving absence."""
    if value in (None, "", "-", "--"):
        return None
    if isinstance(value, bool):
        raise DataError("比例字段不能是布尔值")
    try:
        number = float(value) / divisor
    except (ValueError, TypeError) as exc:
        raise DataError("无效的比例字段") from exc
    if not math.isfinite(number) or not 0 <= number <= 1:
        raise DataError("官方比例超出 0–100%，保留旧数据")
    return number


def _text(value) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", str(value or ""))).strip()


def validate_url(url: str) -> str:
    """Allow exact Tencent hosts and data paths; reject credentials and redirects out."""
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except (TypeError, ValueError) as exc:
        raise DataError("无效的数据地址") from exc
    if p.scheme != "https" or p.username or p.password or port not in (None, 443) or p.fragment:
        raise DataError("只允许经验证的腾讯 HTTPS 数据地址")
    path = urllib.parse.unquote(p.path)
    if "\\" in path or any(x in (".", "..") for x in path.split("/")):
        raise DataError("无效的腾讯数据路径")
    if p.hostname == "mlol.qt.qq.com" and path in API_PATHS:
        return url
    if p.hostname == "game.gtimg.cn" and path.startswith("/images/lol/act/img/"):
        if path.lower().endswith((".json", ".js", ".png", ".jpg", ".jpeg", ".webp")):
            return url
    raise DataError("地址不在腾讯数据白名单中")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, before_redirect: Callable | None = None):
        super().__init__()
        self.before_redirect = before_redirect

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        if self.before_redirect:
            self.before_redirect()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class TencentClient:
    """Bound concurrent fetches with one start-rate limit including redirects."""
    def __init__(self, *, interval=1.01, timeout=15, retries=1, concurrency=4):
        if not math.isfinite(interval) or interval < 0 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("无效的请求间隔或超时")
        if type(retries) is not int or retries < 0:
            raise ValueError("无效的重试次数")
        if type(concurrency) is not int or concurrency < 1 or concurrency > 16:
            raise ValueError("无效的并发请求数")
        self._interval = interval
        self._timeout = timeout
        self._retries = retries
        self._slots = threading.BoundedSemaphore(concurrency)
        self._lock = threading.Lock()
        self._last_request = -math.inf
        # urllib follows redirects synchronously in the requesting thread.
        self._local = threading.local()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            _Redirect(lambda: self._throttle(self._local.cancel)))

    def _throttle(self, cancel: threading.Event) -> None:
        # Only reserve the instant of dispatch. Neither waiting for a slot nor
        # reading a response should serialize other workers' network I/O.
        while not cancel.is_set():
            with self._lock:
                now = time.monotonic()
                wait = self._last_request + self._interval - now
                if wait <= 0:
                    self._last_request = now
                    return
            if cancel.wait(wait):
                break
        raise Cancelled()

    @staticmethod
    def _check_limit(code, message="", headers=None):
        if (str(code) == "429" or (code in (403, 503) and headers and headers.get("Retry-After"))
                or re.search(r"too many requests|rate[ _-]?limit|(?:请求|访问)(?:过于?频繁|频繁|过快|频率过高)|限流",
                             str(message)[:512], re.IGNORECASE)):
            raise RateLimited("腾讯接口暂时限流，请稍后再试。")

    @staticmethod
    def _read(response, cancel, max_bytes):
        done = threading.Event()
        # Keep cancellation responsive even while a socket read is in progress.
        read = getattr(response, "read1", response.read)

        def stop_response():
            while not done.wait(.05):
                if cancel.is_set():
                    try:
                        response.close()
                    except Exception:
                        pass
                    return

        threading.Thread(target=stop_response, daemon=True).start()
        chunks, total = [], 0
        try:
            while not cancel.is_set():
                block = read(min(65536, max_bytes - total + 1))
                if not block:
                    break
                total += len(block)
                if total > max_bytes:
                    raise DataError("腾讯响应超过大小限制")
                chunks.append(block)
        finally:
            done.set()
            # Closing a response during a read can produce either EOF or an
            # exception. Neither may turn a partial body into a successful fetch.
            if cancel.is_set():
                raise Cancelled() from None
        return b"".join(chunks)

    def fetch(self, url: str, cancel: threading.Event | None = None, max_bytes: int = 16_000_000) -> bytes:
        validate_url(url)
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("无效的响应大小限制")
        if cancel is None:
            cancel = threading.Event()
        while not self._slots.acquire(timeout=.05):
            if cancel.is_set():
                raise Cancelled()
        self._local.cancel = cancel
        try:
            for attempt in range(self._retries + 1):
                self._throttle(cancel)
                request = urllib.request.Request(url, headers={
                    "User-Agent": "Haikesi/1.0 (Tencent101 offline data)", "Referer": REFERER,
                    "Accept": "application/json,image/png,image/*;q=0.9,*/*;q=0.1"})
                try:
                    with self._opener.open(request, timeout=self._timeout) as response:
                        validate_url(response.url)
                        self._check_limit(getattr(response, "status", None), getattr(response, "reason", ""),
                                          getattr(response, "headers", None))
                        return self._read(response, cancel, max_bytes)
                except DataError:
                    raise
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    if isinstance(exc, urllib.error.HTTPError):
                        exc.close()
                        self._check_limit(exc.code, exc.reason, exc.headers)
                    if cancel.is_set():
                        raise Cancelled() from None
                    if attempt == self._retries:
                        raise DataError(f"腾讯数据请求失败：{type(exc).__name__}") from exc
                    if cancel.wait(2):
                        raise Cancelled() from None
        finally:
            del self._local.cancel
            self._slots.release()

    def json(self, url: str, cancel: threading.Event | None = None):
        try:
            text = self.fetch(url, cancel).decode("utf-8-sig")
            payload = json.loads(text)
        except (UnicodeError, json.JSONDecodeError) as exc:
            if isinstance(exc, json.JSONDecodeError):
                self._check_limit(None, exc.doc)
            raise DataError("腾讯数据不是有效 JSON，保留旧数据") from exc
        if isinstance(payload, dict):
            message = " ".join(str(payload[key]) for key in ("message", "msg", "errmsg", "error") if key in payload)
            self._check_limit(payload.get("code", payload.get("retcode", payload.get("status"))), message)
        return payload


def field_values(raw: dict) -> dict:
    if not isinstance(raw, dict) or isinstance(raw.get("code"), bool) or raw.get("code") not in (0, "0"):
        raise DataError("腾讯接口业务状态异常")
    body = raw.get("data")
    if not isinstance(body, dict):
        raise DataError("腾讯接口数据不是对象")
    values = body.get("_fieldValues")
    if not isinstance(values, dict) or not values:
        raise DataError("腾讯接口返回空数据")
    out = {}
    for value in values.values():
        try:
            inner = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError) as exc:
            raise DataError("腾讯接口字段格式变化") from exc
        if not isinstance(inner, dict):
            raise DataError("腾讯接口字段不是对象")
        out.update(inner)
    return out


def parse_heroes(raw) -> dict:
    rows = raw.get("hero") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or not rows:
        raise DataError("英雄字典为空")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DataError("英雄字典行格式异常")
        hid = _id(row.get("heroId"))
        name, alias = _text(row.get("title") or row.get("name")), str(row.get("alias") or "")
        if not name or not re.fullmatch(r"[A-Za-z0-9]+", alias):
            raise DataError("英雄字典字段异常")
        result[hid] = {"id": hid, "name": name, "alias": alias, "nick": _text(row.get("name")),
                       "keywords": str(row.get("keywords") or ""), "icon": f"{GTIMG}/champion/{alias}.png"}
    return result


def parse_augments(raw) -> dict:
    if not isinstance(raw, list) or not raw:
        raise DataError("强化字典为空")
    result = {}
    for row in raw:
        if not isinstance(row, dict):
            raise DataError("强化字典格式异常")
        modes = [x.strip() for x in str(row.get("mode") or "").split(",")]
        if "KIWI" not in modes and "KIWI_JADE" not in modes:
            continue
        aid = _id(row.get("augmentID"))
        name = _text(row.get("name_cn"))
        if not name:
            raise DataError("强化名称缺失")
        icon = str(row.get("small_Icon") or row.get("large_Icon") or "")
        if icon:
            validate_url(icon)
        result[aid] = {"id": aid, "name": name, "rarity": RARITY.get(row.get("level")),
                       "desc": _text(row.get("tooltip") or row.get("desc")), "icon": icon,
                       "modes": modes, "is_new": bool(row.get("isNew")), "is_pbe": bool(row.get("isPBE"))}
    if not result:
        raise DataError("官方字典未包含海克斯大乱斗数据")
    return result


def parse_items(raw) -> dict:
    rows = raw.get("items") if isinstance(raw, dict) else None
    if not isinstance(rows, list) or not rows:
        raise DataError("装备字典为空")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise DataError("装备字典行格式异常")
        iid = _id(row.get("itemId"))
        icon = str(row.get("iconPath") or "")
        if icon:
            validate_url(icon)
        result[iid] = {"id": iid, "name": _text(row.get("name")), "icon": icon,
                       "desc": _text(row.get("plaintext") or row.get("description")),
                       "price": _integer(row.get("total"))}
    return result


def _rank_ids(fields: list[str], index: int, limit: int) -> list[str]:
    """Optional comma-delimited rankings. Keep the first position of each valid ID."""
    ids = []
    if index < len(fields):
        for token in fields[index].split(","):
            token = token.strip()
            if re.fullmatch(r"[1-9][0-9]{0,9}", token) and token not in ids:
                ids.append(token)
                if len(ids) == limit:
                    break
    return ids


def parse_hero_rank(raw) -> tuple[str | None, dict]:
    fv = field_values(raw)
    if not isinstance(fv.get("listcollect"), str) or not fv["listcollect"]:
        raise DataError("英雄榜为空")
    result = {}
    for record in filter(None, fv["listcollect"].split("#")):
        f = record.split("_")
        if len(f) < 5:
            raise DataError("英雄榜字段数量变化")
        hid = _id(f[0])
        result[hid] = {"rank": _rank(f[1]), "win": rate(f[3]), "pick": rate(f[4]),
                       "top_augments": _rank_ids(f, 10, 3)}
    if not result:
        raise DataError("英雄榜没有有效记录")
    return _date(fv.get("dtstatdate")), result


def parse_augment_rank(raw) -> tuple[str | None, dict]:
    fv = field_values(raw)
    if not isinstance(fv.get("augmentlist"), str) or not fv["augmentlist"]:
        raise DataError("强化榜为空")
    result = {}
    for record in filter(None, fv["augmentlist"].split("#")):
        f = record.split("_")
        if len(f) < 7:
            raise DataError("强化榜字段数量变化")
        aid = _id(f[0])
        result[aid] = {"pick": rate(f[2]), "pick_rank": _rank(f[3]), "win": rate(f[5]), "win_rank": _rank(f[6]),
                       "best_heroes": _rank_ids(f, 8, 6)}
    if not result:
        raise DataError("强化榜没有有效记录")
    return _date(fv.get("dtstatdate")), result


def _rank_view(key: str, env: dict) -> dict:
    """Read missing lists from a verified legacy snapshot without changing its hashed data."""
    field, parser = (("top_augments", parse_hero_rank) if key == "hero_rank"
                     else ("best_heroes", parse_augment_rank))
    rows = env["data"]
    if all(field in row for row in rows.values()):
        return rows
    # Raw responses in older caches were not covered by the parsed-data hash.
    # Accept the extra IDs only when the date and all previously stored fields
    # reproduce exactly. Never combine an old ranking with a different snapshot.
    fallback = {rid: {field: [], **row} for rid, row in rows.items()}
    try:
        date, parsed = parser(env.get("raw"))
    except (TypeError, ValueError):
        return fallback
    stored_date = env["metadata"].get("stat_date")
    if date and stored_date and date != _date(stored_date):
        return fallback
    if parsed.keys() != rows.keys() or any(
            {field: parsed[rid][field], **row} != parsed[rid] for rid, row in rows.items()):
        return fallback
    return parsed


def _object(value) -> dict:
    if value in (None, ""):
        return {}
    try:
        obj = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError) as exc:
        raise DataError("英雄详情子表格式异常") from exc
    if not isinstance(obj, dict):
        raise DataError("英雄详情子表不是对象")
    return obj


def _items(value, delimiter=r"[,&]") -> list[str]:
    return [_id(x.strip()) for x in re.split(delimiter, str(value or "")) if x.strip()]


def _skills(value) -> list[str]:
    raw = str(value or "").split("&")
    if any(x and x not in SKILL_KEYS for x in raw):
        raise DataError("未知的官方技能编号")
    return [SKILL_KEYS[x] for x in raw if x]


def _grade(value) -> str | None:
    if value in (None, ""):
        return None
    value = str(value).strip()
    if value not in ("S", "A", "B", "C", "D", "S+", "S-", "A+", "A-"):
        raise DataError("未知的官方强化评级")
    return value


def empty_detail() -> dict:
    return {"date": None, "augments": [], "builds": {k: [] for k in ("core", "full", "start", "shoes", "other")}, "skills": [], "partners": []}


def _has_detail_data(detail: dict) -> bool:
    # empty_detail() has a nonempty builds dictionary even when every list is empty.
    builds = detail.get("builds")
    return isinstance(builds, dict) and bool(
        detail.get("augments") or detail.get("skills") or detail.get("partners") or any(builds.values()))


def parse_hero_detail(raw, expected_hero: str | None = None) -> dict:
    fv = field_values(raw)
    if not any(k in fv for k in ("augment_json_irank", "augment_json", "itemcore_json", "skill_json")):
        raise DataError("英雄详情缺少已知字段")
    out = empty_detail()
    out["date"] = _date(fv.get("dtstatdate"))
    augments = {}
    raw_augments = fv.get("augment_json_irank") or fv.get("augment_json") or ""
    for section in filter(None, str(raw_augments).split("&")):
        group, separator, body = section.partition(":")
        if not separator or group not in ("255", *RARITY):
            raise DataError("强化分组格式变化")
        for rec in filter(None, body.split("#")):
            f = rec.split("|")
            if len(f) < 5:
                raise DataError("强化详情字段数量变化")
            hero, aid = _id(f[1]), _id(f[2])
            if expected_hero and hero != str(expected_hero):
                raise DataError("英雄详情与请求英雄不一致")
            row = augments.setdefault(aid, {"id": aid, "rarity": None, "rank": None, "tier": None,
                "pick": None, "overall_rank": None, "overall_tier": None})
            rank, tier, pick = _rank(f[0]), _grade(f[5] if len(f) > 5 else None), rate(f[4])
            if group == "255":
                row.update(overall_rank=rank, overall_tier=tier, pick=pick)
            else:
                row.update(rarity=RARITY[group], rank=rank, tier=tier)
                if row["pick"] is None:
                    row["pick"] = pick
    out["augments"] = list(augments.values())
    builds = out["builds"]
    for record in filter(None, str(fv.get("itemover_rec") or "").split(";")):
        f = record.split("_")
        if len(f) < 4:
            raise DataError("完整出装格式变化")
        items = _items(f[1])
        if items:
            builds["full"].append({"items": items, "pick": rate(f[2]), "win": rate(f[3])})
    for source, target, item_field in (("itemcore_json", "core", "itemcore"), ("itemone_json", "other", "itemone")):
        for _, row in sorted(_object(fv.get(source)).items(), key=lambda x: int(x[0])):
            if not isinstance(row, dict):
                raise DataError("出装行不是对象")
            items = _items(row.get(item_field))
            if items:
                builds[target].append({"items": items, "win": rate(row.get("winrate"), 10000), "pick": rate(row.get("showrate"), 10000)})
        builds[target].sort(key=lambda row: (row["win"] is not None, row["win"] or 0), reverse=True)
    for source, target in (("itemout", "start"), ("itemshoes", "shoes")):
        for record in filter(None, str(fv.get(source) or "").split("#")):
            f = record.split("$")
            if len(f) < 3:
                raise DataError("出门装或鞋子格式变化")
            items = _items(f[0])
            if items:
                builds[target].append({"items": items, "pick": rate(f[1]), "win": rate(f[2])})
    for _, row in sorted(_object(fv.get("skill_json")).items(), key=lambda x: int(x[0])):
        if not isinstance(row, dict):
            raise DataError("技能加点行不是对象")
        sequences = []
        for _, seq in sorted(_object(row.get("sks")).items(), key=lambda x: int(x[0])):
            if not isinstance(seq, dict):
                raise DataError("技能加点顺序不是对象")
            sequences.append({"seq": _skills(seq.get("sk")), "pick": rate(seq.get("sk_s"), 10000), "win": rate(seq.get("sk_w"), 10000)})
        out["skills"].append({"max": _skills(row.get("qwe")), "pick": rate(row.get("qwe_s"), 10000),
                              "win": rate(row.get("qwe_w"), 10000), "sequences": sequences})
    for record in filter(None, str(fv.get("championid_json") or "").split("#")):
        f = record.split("|")
        if len(f) < 4:
            raise DataError("搭档数据格式变化")
        out["partners"].append({"hero": _id(f[0]), "win": rate(f[1]), "pick": rate(f[2]), "rank": _rank(f[3])})
    if not _has_detail_data(out):
        raise DataError("英雄详情没有有效记录")
    return out


def atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    try:
        with tmp.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


class _UpdateTimeout(Exception):
    pass


class _Downloads:
    """Bound network concurrency. The reminder deadline never cancels work."""
    def __init__(self, cancel, deadline):
        self.cancel = cancel
        self.deadline = deadline
        self.workers = UPDATE_WORKERS if deadline is not None else 1
        self.pool = concurrent.futures.ThreadPoolExecutor(self.workers, thread_name_prefix="tencent-fetch")

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def batch(self, entries, fetch):
        # Submit only the next few requests. The coordinator handles completion,
        # validation and writes in order of arrival, with no shared file writers.
        remaining = iter(entries)
        active = {}
        while True:
            self.check()
            while len(active) < self.workers:
                entry = next(remaining, None)
                if entry is None:
                    break
                key, url = entry
                active[self.pool.submit(fetch, url, self.cancel)] = key
            if not active:
                return
            completed, _ = concurrent.futures.wait(active, timeout=.05,
                                                    return_when=concurrent.futures.FIRST_COMPLETED)
            for future in completed:
                self.check()
                yield active.pop(future), future

    def one(self, fetch, url):
        _, future = next(self.batch([(None, url)], fetch))
        return future.result()

    def close(self):
        # urllib's per-socket timeout cannot bound a stalled lookup. A late
        # response has no path back into the cache after the coordinator exits.
        self.pool.shutdown(wait=False, cancel_futures=True)


class DataStore:
    """Read bundled snapshots first, overlay individually validated cached resources."""
    def __init__(self, bundled: Path, cache: Path, *, client=None):
        self.bundled, self.cache = Path(bundled), Path(cache)
        self._loaded = {}
        self._lock = threading.RLock()
        self._update_lock = threading.Lock()
        self._icon_checks = {}
        self._icon_manifests = {}
        self._supplement = None
        self.title_revision = 0
        self.client = client if client is not None else TencentClient(
            interval=UPDATE_REQUEST_INTERVAL, timeout=6, retries=0, concurrency=UPDATE_WORKERS)

    @staticmethod
    def _key(key: str) -> str:
        key = str(key).replace("hero_detail/", "hero_").replace("hero_detail:", "hero_").replace("hero:", "hero_")
        if not _KEY.fullmatch(key):
            raise DataError("无效的数据资源名")
        return key

    def _resource(self, key: str) -> dict:
        key = self._key(key)
        with self._lock:
            if key in self._loaded:
                return self._loaded[key]
            # A previous install may have a perfectly valid but older cache.
            # Pick the newest verified observation. Cache wins ties.
            best, best_date = None, ""
            for directory in dict.fromkeys((self.cache, self.bundled)):
                try:
                    env = json.loads((directory / f"{key}.json").read_text(encoding="utf-8"))
                    if not isinstance(env, dict) or env.get("schema_version") != 1 or not isinstance(env.get("data"), dict):
                        continue
                    if key in ("hero_rank", "augment_rank") and not all(isinstance(row, dict) for row in env["data"].values()):
                        continue
                    if not env["data"] or (key.startswith("hero_") and key != "hero_rank"
                                           and not _has_detail_data(env["data"])):
                        continue
                    meta = env.get("metadata") or {}
                    if not isinstance(meta, dict) or meta.get("source") != SOURCE:
                        continue
                    validate_url(meta.get("source_url", ""))
                    canonical = json.dumps(env["data"], ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                    if hashlib.sha256(canonical).hexdigest() != meta.get("sha256"):
                        continue
                    date = _date(meta.get("stat_date") or meta.get("checked_for_stat_date")) or ""
                    if best is None or date > best_date:
                        best, best_date = env, date
                except (OSError, ValueError, TypeError):
                    continue
            if best is not None:
                if key in ("hero_rank", "augment_rank"):
                    # Derived once at load time, after choosing the newest valid
                    # source. Preserve the exact data covered by metadata.sha256.
                    best["_rank_view"] = _rank_view(key, best)
                self._loaded[key] = best
                return best
            return {"data": {}, "metadata": {}}

    def _get(self, key):
        return copy.deepcopy(self._resource(key)["data"])

    def heroes(self) -> dict:
        return self._get("heroes")

    def augments(self) -> dict:
        entries = self._get("augments")
        # Tencent 101 ranks ARAM_Quest_VoidImmolation, but the 16.24 KIWI
        # dictionary omits its card title. Apply this to the verified copy
        # only. Neither the snapshot nor later cache updates need patching.
        if entries and "1361" not in entries:
            entries["1361"] = {"id": "1361", "name": "艾卡西亚的陷落", "rarity": "prismatic",
                               "modes": ["KIWI"], "icon": "", "desc": "", "is_new": False,
                               "is_pbe": False, "name_source": "游戏卡面"}
        with self._lock:
            if self._supplement is None:
                self._supplement = {}
                try:
                    self._supplement = self._validated_titles(self.cache / "titles.json")
                except (OSError, ValueError, RecursionError):
                    pass
            extra = self._supplement
        if extra:
            rank = self.augment_rank()
            for aid, name in extra.items():
                if aid not in entries and aid in rank:
                    entries[aid] = {"id": aid, "name": name, "rarity": None, "icon": "", "desc": "",
                                    "modes": ["KIWI"], "name_source": "本地补充"}
        return entries

    def _validated_titles(self, path):
        from .vision.matcher import normalize
        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise DataError("补充表里有重复编号")
            return dict(pairs)
        with path.open("rb") as f:
            raw = f.read(16385)
        if len(raw) > 16384:
            raise DataError("卡名补充表过大")
        rows = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(rows, dict) or len(rows) > 128:
            raise DataError("补充表应为不超过 128 条的编号与名称对照表")
        observed = {normalize(a.get("name", "")) for a in self._resource("augments")["data"].values()}
        observed.add("艾卡西亚的陷落")
        ranked = self.augment_rank()
        accepted = {}
        for aid, name in rows.items():
            if (not re.fullmatch(r"[1-9][0-9]{0,8}", aid) or not isinstance(name, str)
                    or not re.fullmatch(r"[一-鿿A-Za-z0-9 ·：:！!，、？?（）-]{2,32}", name)
                    or len(normalize(name)) < 2):
                raise DataError("强化编号或卡名无效")
            if aid in ranked and aid not in self._resource("augments")["data"] and aid != "1361":
                if normalize(name) in observed:
                    raise DataError("卡名与已有强化重复")
                observed.add(normalize(name))
                accepted[aid] = name
        return accepted

    def import_titles(self, path):
        with self._lock:
            extra = self._validated_titles(path)
            if not extra:
                raise DataError("没有可补充的榜单卡名")
            atomic_json(self.cache / "titles.json", extra)
            self._supplement = extra
            self.title_revision += 1
            return len(extra)

    def items(self) -> dict:
        entries = self._get("items")
        # Supplement only the display copy. An official entry always wins.
        for iid, (base, name) in TEAR_UPGRADES.items():
            source = entries.get(base)
            if iid not in entries and isinstance(source, dict) and source.get("name"):
                entries[iid] = {"id": iid, "name": name, "icon": f"{GTIMG}/item/{iid}.png",
                                "desc": f"由{source['name']}升级", "price": source.get("price"),
                                "name_source": "游戏客户端"}
        return entries

    def hero_rank(self) -> dict:
        env = self._resource("hero_rank")
        return copy.deepcopy(env.get("_rank_view", env["data"]))

    def augment_rank(self) -> dict:
        env = self._resource("augment_rank")
        return copy.deepcopy(env.get("_rank_view", env["data"]))

    def hero_detail(self, hero_id) -> dict:
        detail = self._get("hero_" + _id(hero_id)) or empty_detail()
        # Official statistics can reference transformed or newly added items
        # that are not yet in Tencent's static dictionary. Preserve their IDs
        # and expose the gap; never invent a name or drop part of a combination.
        known = self.items()
        detail["unknown_items"] = sorted({iid for rows in detail.get("builds", {}).values()
                                          for row in rows for iid in row.get("items", []) if iid not in known}, key=int)
        return detail

    def recommend(self, hero_id, augment_ids) -> list[dict]:
        from .recommendation import recommend
        return recommend(self, hero_id, augment_ids)

    def metadata(self, resource_key: str) -> dict:
        return copy.deepcopy(self._resource(resource_key)["metadata"])

    def icon_path(self, url: str) -> Path | None:
        if not url:
            return None
        validate_url(url)
        filename = hashlib.sha256(url.encode("utf-8")).hexdigest() + ".img"
        for directory in (self.cache, self.bundled):
            p = directory / "icons" / filename
            try:
                manifest_path = directory / "icon_manifest.json"
                info = manifest_path.stat()
                version = (info.st_mtime_ns, info.st_size, info.st_ino)
                with self._lock:
                    stamp, manifest = self._icon_manifests.get(directory, (None, None))
                if stamp != version:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    with self._lock:
                        self._icon_manifests[directory] = (version, manifest)
                if not isinstance(manifest, dict) or manifest.get("source") != SOURCE or not isinstance(manifest.get("icons"), dict):
                    continue
                entry = manifest["icons"].get(url, {})
                if not isinstance(entry, dict) or entry.get("file") != "icons/" + filename:
                    continue
                expected = entry.get("sha256")
                info = p.stat()
                if not p.is_file() or info.st_size > 8_000_000:
                    continue
                identity = (str(p), info.st_mtime_ns, info.st_size, expected)
                with self._lock:
                    valid = self._icon_checks.get(identity)
                if valid is None:
                    valid = hashlib.sha256(p.read_bytes()).hexdigest() == expected
                    with self._lock:
                        self._icon_checks[identity] = valid
                if valid:
                    return p
            except (OSError, ValueError, TypeError):
                continue
        return None

    def due(self) -> bool:
        try:
            state = json.loads((self.cache / "_update_state.json").read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                return True
            last = datetime.fromisoformat(state["last_successful_check"])
            if last.tzinfo is None:
                return True
            elapsed = datetime.now(timezone.utc) - last
            return elapsed < timedelta(0) or elapsed >= timedelta(hours=24)
        except (OSError, ValueError, KeyError, TypeError):
            return True

    def referenced_icons(self) -> set[str]:
        """Include both forms of Tear items even if the current builds list only one."""
        urls = {row["icon"] for row in [*self.heroes().values(), *self.augments().values()] if row.get("icon")}
        item_ids = set(TEAR_UPGRADES)
        item_ids.update(base for base, _ in TEAR_UPGRADES.values())
        for hid in self.heroes():
            for rows in self._resource("hero_" + _id(hid))["data"].get("builds", {}).values():
                for row in rows:
                    item_ids.update(row.get("items", []))
        items = self.items()
        urls.update(items[i]["icon"] for i in item_ids if i in items and items[i].get("icon"))
        return urls

    def update_icons(self, cancel: threading.Event, progress: Callable | None = None, *, downloads=None) -> dict:
        """Download newly referenced official icons; bundled assets avoid repeat requests."""
        manifest_path = self.cache / "icon_manifest.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("source") != SOURCE or not isinstance(manifest.get("icons"), dict):
                raise ValueError("invalid icon manifest")
        except (OSError, ValueError):
            manifest = {"source": SOURCE, "icons": {}}
        urls = sorted(self.referenced_icons())
        errors, downloaded = {}, 0
        if progress:
            progress({"key": "icons", "status": "checking", "index": 0, "total": len(urls)})
        for index, url in enumerate(urls, 1):
            if downloads:
                downloads.check()
            if cancel.is_set():
                raise Cancelled()
            if self.icon_path(url):
                if progress and (index % 25 == 0 or index == len(urls)):
                    progress({"key": "icons", "status": "cached", "index": index, "total": len(urls)})
                continue
            if progress:
                progress({"key": "icons", "status": "fetching", "index": index, "total": len(urls)})
            try:
                def fetch_icon(address, event):
                    return self.client.fetch(address, event, max_bytes=8_000_000)
                content = downloads.one(fetch_icon, url) if downloads else fetch_icon(url, cancel)
                if not (content.startswith(b"\x89PNG\r\n\x1a\n") or content.startswith(b"\xff\xd8\xff") or
                        content.startswith(b"RIFF") and content[8:12] == b"WEBP"):
                    raise DataError("腾讯图标不是支持的图片")
                if cancel.is_set():
                    raise Cancelled()
                filename = hashlib.sha256(url.encode("utf-8")).hexdigest() + ".img"
                destination = self.cache / "icons" / filename
                destination.parent.mkdir(parents=True, exist_ok=True)
                tmp = destination.with_suffix(".tmp")
                tmp.write_bytes(content)
                os.replace(tmp, destination)
                manifest["icons"][url] = {"file": "icons/" + filename, "sha256": hashlib.sha256(content).hexdigest(), "fetched_at": utc_now()}
                atomic_json(manifest_path, manifest)
                downloaded += 1
            except (Cancelled, RateLimited):
                raise
            except (DataError, OSError) as exc:
                errors[url] = str(exc)
            if progress:
                progress({"key": "icons", "status": "error" if url in errors else "updated",
                          "index": index, "total": len(urls)})
        return {"downloaded": downloaded, "errors": errors}

    def _save(self, key, raw, parsed, url, stat_date=None, requested_date=None, checked_for=None):
        validate_url(url)
        canonical = json.dumps(parsed, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        metadata = {"source": SOURCE, "source_url": url, "stat_date": stat_date or requested_date,
                    "date_basis": "response" if stat_date else "request" if requested_date else "not_provided",
                    "fetched_at": utc_now(), "patch": raw.get("version") if isinstance(raw, dict) else None,
                    "checked_for_stat_date": checked_for, "sha256": hashlib.sha256(canonical).hexdigest()}
        env = {"schema_version": 1, "metadata": metadata, "data": parsed, "raw": raw}
        atomic_json(self.cache / f"{self._key(key)}.json", env)
        with self._lock:
            self._loaded[key] = env

    def update(self, cancel: threading.Event, progress: Callable | None = None, *, include_icons: bool = True,
               deadline: float | None = None, priority_hero: str | None = None) -> dict:
        """Refresh every resource. ``deadline`` is retained as a soft UI reminder only.

        The coordinator never aborts because the reminder elapsed. Each successful
        response is checkpointed, so a genuine cancellation or shutdown can resume
        without discarding completed heroes.
        """
        if not self._update_lock.acquire(blocking=False):
            return {"complete": False, "cancelled": False, "busy": True, "updated": [], "errors": {}}
        downloads = _Downloads(cancel, deadline)
        result = {"complete": False, "cancelled": False, "updated": [], "errors": {},
                  "hero_count": 0, "hero_total": 0, "hero_cached": 0}

        def notify(key, status, index=0, total=0, message=""):
            if progress:
                progress({"key": key, "status": status, "index": index, "total": total, "message": message})

        try:
            pending_path = self.cache / "_update_pending.json"
            try:
                pending = json.loads(pending_path.read_text(encoding="utf-8"))
                if (not isinstance(pending, dict) or not isinstance(pending.get("done"), list)
                        or any(not isinstance(key, str) or not _KEY.fullmatch(key) for key in pending["done"])):
                    raise ValueError("invalid pending update")
            except (OSError, ValueError):
                pending = {"done": []}
            done = set(pending["done"])
            notify("augment_rank", "fetching")
            raw = downloads.one(self.client.json, URLS["augment_rank"])
            stat_date, parsed = parse_augment_rank(raw)
            if not stat_date or stat_date < (self.metadata("augment_rank").get("stat_date") or ""):
                raise DataError("强化榜统计日期缺失或早于本地数据")
            result["stat_date"] = stat_date
            if pending.get("target_date") != stat_date:
                done.clear()
            downloads.check()
            self._save("augment_rank", raw, parsed, URLS["augment_rank"], stat_date, checked_for=stat_date)
            result["updated"].append("augment_rank")
            notify("augment_rank", "updated")
            atomic_json(pending_path, {"target_date": stat_date, "done": sorted(done)})

            def collect(jobs, *, hero_details=False):
                total = len(jobs)
                to_fetch = []
                for key, (url, _) in jobs.items():
                    downloads.check()
                    meta = self.metadata(key)
                    if hero_details and deadline is not None:
                        # The actual response date matters: a request for a new
                        # day can still return yesterday's hero statistics.
                        detail = self._resource(key)["data"]
                        valid = (meta.get("stat_date") == stat_date and detail.get("date") == stat_date
                                 and isinstance(detail.get("augments"), list) and bool(detail.get("builds")))
                    else:
                        valid = key in done and meta.get("checked_for_stat_date") == stat_date
                    if valid:
                        if hero_details:
                            result["hero_count"] += 1
                            result["hero_cached"] += 1
                        continue
                    to_fetch.append((key, url))
                offset = total - len(to_fetch)
                if not to_fetch:
                    return
                notify(to_fetch[0][0], "fetching", offset + 1, total)
                for index, (key, future) in enumerate(downloads.batch(to_fetch, self.client.json), offset + 1):
                    url, parser = jobs[key]
                    try:
                        raw_data = future.result()
                        data = parser(raw_data)
                        date = None
                        if isinstance(data, tuple):
                            date, data = data
                        elif hero_details:
                            date = data.get("date")
                        if hero_details or key == "hero_rank":
                            if (date and date != stat_date) or (hero_details and not date):
                                raise DataError("英雄统计日期与强化榜不一致")
                            if (self.metadata(key).get("stat_date") or "") > stat_date:
                                raise DataError("保留日期较新的本地数据")
                        downloads.check()
                        self._save(key, raw_data, data, url, date, stat_date if key == "hero_rank" else None, stat_date)
                        result["updated"].append(key)
                        if hero_details:
                            result["hero_count"] += 1
                        done.add(key)
                        atomic_json(pending_path, {"target_date": stat_date, "done": sorted(done)})
                        notify(key, "updated", index, total)
                    except (Cancelled, RateLimited):
                        raise
                    except (DataError, OSError, ValueError, TypeError) as exc:
                        result["errors"][key] = str(exc)
                        notify(key, "error", index, total, str(exc))

            date_arg = stat_date.replace("-", "")
            collect({"heroes": (URLS["heroes"], parse_heroes),
                     "augments": (URLS["augments"], parse_augments),
                     "items": (URLS["items"], parse_items),
                     "hero_rank": (ODP + "/fuwen_aram_hero_rank_v2?dtstatdate=" + date_arg, parse_hero_rank)})
            heroes = self.heroes()
            if not heroes:
                raise DataError("没有可用的官方英雄字典")
            result["hero_total"] = len(heroes)
            ids = sorted(heroes, key=lambda hid: (hid != str(priority_hero), int(hid)))
            collect({"hero_" + hid: (ODP + "/fuwen_hero_rank?championid=" + hid,
                                     lambda obj, expected=hid: parse_hero_detail(obj, expected))
                     for hid in ids}, hero_details=True)
            downloads.check()
            if include_icons:
                notify("icons", "checking")
                icons = self.update_icons(cancel, progress, downloads=downloads)
                result["icons_downloaded"] = icons["downloaded"]
                result["errors"].update({"icon:" + url: error for url, error in icons["errors"].items()})
            downloads.check()
            if not result["errors"]:
                atomic_json(self.cache / "_update_state.json", {"last_successful_check": utc_now(), "stat_date": stat_date})
                pending_path.unlink(missing_ok=True)
                result["complete"] = True
        except _UpdateTimeout:
            cancel.set()
            result["timed_out"] = True
        except RateLimited as exc:
            cancel.set()
            result["rate_limited"] = True
            result["errors"]["update"] = str(exc)
        except Cancelled:
            result["cancelled"] = True
        except (DataError, OSError, ValueError, TypeError) as exc:
            result["errors"]["update"] = str(exc)
        finally:
            downloads.close()
            self._update_lock.release()
        notify("update", "complete" if result["complete"] else "paused" if result["cancelled"] else "error")
        return result


def stale(metadata: dict, now: datetime | None = None) -> bool:
    """An observation date is China-local; never confuse it with download time."""
    date = metadata.get("stat_date")
    if not date:
        return False
    try:
        observed = datetime.fromisoformat(date).replace(tzinfo=timezone(timedelta(hours=8)))
        return (now or datetime.now(timezone.utc)) - observed > timedelta(hours=72)
    except (TypeError, ValueError):
        return False
