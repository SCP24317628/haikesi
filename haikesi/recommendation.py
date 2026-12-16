"""Keep Tencent's ranks separate from AramHex end-of-game holder samples."""
from __future__ import annotations

from .pentakill import SKILL_KEYS, SKILL_TITLES, skill_recommendations, skill_result, skill_statistics
from .runtime import percent


def top_augments(store, hero_id, detail) -> list[str]:
    """Tencent's ordered 顶级符文 for the same observation as the displayed ranks."""
    if not hero_id:
        return []
    hid = str(hero_id)
    date = store.metadata("hero_" + hid).get("stat_date")
    if date and store.metadata("hero_rank").get("stat_date") == date:
        ids = store.hero_rank().get(hid, {}).get("top_augments", [])
        if ids:
            return ids[:3]
    # Older caches and interrupted updates may not have a matching hero list.
    # Only a complete, unambiguous top three in the hero's 255 group qualifies.
    first = sorted((r["overall_rank"], r["id"]) for r in detail.get("augments", [])
                   if r.get("overall_rank") in (1, 2, 3))
    if [rank for rank, _ in first] == [1, 2, 3] and len({aid for _, aid in first}) == 3:
        return [aid for _, aid in first]
    return []


def best_heroes(row) -> list[str]:
    """The 101 leaderboard displays the first five portraits of six returned IDs."""
    return row.get("best_heroes", [])[:5]


def hero_matches(store, hero_id, detail, overall) -> tuple[list[str], set[str]]:
    top = top_augments(store, hero_id, detail)
    if not hero_id:
        return top, set()
    hid = str(hero_id)
    date = store.metadata("hero_" + hid).get("stat_date")
    if not date or store.metadata("augment_rank").get("stat_date") != date:
        return top, set()
    return top, {aid for aid, row in overall.items() if hid in best_heroes(row)}


def match_label(aid, top, suited) -> str:
    if aid in top:
        return "双榜优选" if aid in suited else "英雄前三"
    return "最适配" if aid in suited else ""


def _holder_rows(rows: list[dict], hero_id) -> None:
    """Read only the current hero's sample, even if 101 has no rank for this card."""
    from . import aramhex

    metadata = aramhex.metadata() if hero_id else {}
    skills = skill_statistics(hero_id) if any(row["id"] in SKILL_KEYS for row in rows) else {}
    for row in rows:
        if not row["known"] or row["id"] == "3176":
            continue
        key = SKILL_KEYS.get(row["id"])
        stats = None
        if hero_id:
            stats = skills[key]["stats"] if key else aramhex.augment_stats(hero_id, row["id"])
        row.update(holder_stats=stats, holder_source="AramHex", holder_date=metadata.get("stat_date"),
                   holder_patch=metadata.get("patch"))
        if key:
            rate, sample = skill_result(stats)
            text = f"持有胜率 {rate} · {sample}" if rate else "暂无持有样本" if hero_id else "请选择英雄"
            row.update(skill_key=key, skill_name=skills[key]["name"], skill_priority=None,
                       skill_rate=rate, skill_sample=sample, tier=None, rank=None,
                       rank_scope=None, pick=None, pick_rate=None, source="AramHex",
                       stat_date=metadata.get("stat_date"), message=text)
            continue
        if stats and stats["low_sample"]:
            text = f'小样本 {stats["wins"]:,}胜 {stats["losses"]:,}负'
        elif stats:
            text = f'持有胜率 {percent(stats["win_rate"])} {stats["games"]:,}人次'
        else:
            text = "暂无持有样本" if hero_id else "请选择英雄"
        row["reason"] = text if hero_id else ""
        if hero_id and not (row["rank"] and row["tier"]):
            row["message"] = row["hero_name"] + " · 暂无排名"


def recommend(store, hero_id, augment_ids: list[str | None], *, pure_mode=False) -> list[dict]:
    dictionary = store.augments()
    overall = {} if pure_mode else store.augment_rank()
    hero = store.heroes().get(str(hero_id)) if hero_id else None
    known_hero = hero is not None
    detail = store.hero_detail(str(hero_id)) if known_hero else {}
    top, suited = ([], set()) if pure_mode else hero_matches(store, hero_id if known_hero else None, detail, overall)
    by_id = {str(row["id"]): row for row in detail.get("augments", [])}
    rows = []
    for raw_id in augment_ids:
        aid = str(raw_id) if raw_id is not None else None
        aug = dictionary.get(aid, {})
        if pure_mode and not aug and aid in SKILL_TITLES:
            aug = {"name": SKILL_TITLES[aid]}
        official = by_id.get(aid, {}) if aug else {}
        use_overall = official.get("overall_rank") is not None
        hero_tier = official.get("overall_tier") if use_overall else official.get("tier")
        hero_rank = official.get("overall_rank") if use_overall else official.get("rank")
        rows.append({"id": aid, "name": aug.get("name", "识别中" if aid is None else "未收录强化"),
                     "hero_name": hero.get("name", "") if hero else "",
                     "match": match_label(aid, top, suited) if aug and official else "",
                     "rarity": official.get("rarity") or aug.get("rarity"), "tier": hero_tier,
                     "rank": hero_rank,
                     "rank_scope": "hero_overall" if official.get("overall_rank") else "hero_rarity" if official.get("rank") else None,
                     "pick": official.get("pick"), "overall_win": overall.get(aid, {}).get("win"),
                     "pick_rate": official.get("pick"), "global_win_rate": overall.get(aid, {}).get("win"),
                     "preferred": False, "known": bool(aug), "source": "腾讯101",
                     "stat_date": store.metadata("hero_" + str(hero_id)).get("stat_date") if detail else None,
                     "overall_stat_date": None if pure_mode else store.metadata("augment_rank").get("stat_date"),
                     "message": "请选择英雄" if not known_hero else "" if hero_tier and hero_rank is not None else "暂无官方数据"})
    if pure_mode:
        _holder_rows(rows, str(hero_id) if known_hero else None)
        return rows
    if any(row["id"] in SKILL_KEYS for row in rows):
        skill_recommendations(rows, hero_id if known_hero else None)
        return rows
    complete = len(rows) in (3, 4) and all(row["known"] for row in rows) and len({r["id"] for r in rows}) == len(rows)
    if not complete or not detail:
        return rows
    records = [by_id.get(row["id"], {}) for row in rows]
    if all(row.get("overall_rank") is not None for row in records):
        if not all(row.get("overall_tier") for row in records):
            return rows
        ranks = [row["overall_rank"] for row in records]
    elif (all(row.get("rank") is not None and row.get("tier") and row.get("rarity") for row in records)
          and len({row["rarity"] for row in records}) == 1):
        ranks = [row["rank"] for row in records]
        # Keep the visible rank and grade on the same scope used to select the
        # preferred card; otherwise a displayed #2 could mysteriously beat #1.
        for result, record in zip(rows, records):
            result.update(rank=record["rank"], tier=record["tier"], rank_scope="hero_rarity", message="")
    else:
        return rows
    best = min(ranks)
    # A tied ranking does not justify inventing a tie-breaker from overall win rate.
    if ranks.count(best) == 1:
        rows[ranks.index(best)]["preferred"] = True
    return rows
