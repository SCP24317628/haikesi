"""One explicit keypress, one report for the current Mayhem champion-select room."""
from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
import re
import time

from .draft_composition import analyze
from .draft_stats import Stats, labels, method, summarize
from .game import (DRAFT_CHAT_LIMIT, HEX_QUEUES, DraftChanged, DraftUncertain, GameClient,
                   GameState, _LCUError, report_size_ok)
from .report_lines import format_lines
from .runtime import percent

KEY = "F6"
OPPONENT_KEY = "F7"
COACH_KEY = "F8"
HISTORY_QUEUE = 2400  # Official ARAM: Mayhem matchmaking, even in a custom room.
SAMPLES = (20, 50, 100)
STALE = "已离开选人或队伍发生变化，未发送简报。"
WAITING = "选人队聊尚未就绪，请稍后再试。"


@dataclass(frozen=True)
class Result:
    status: str
    text: str = field(default="", repr=False)
    uncertain: bool = False
    detail: str = field(default="", repr=False)
    roster: tuple = field(default=(), repr=False)
    receipt: str = ""
    valid_count: int | None = None


def selecting(state: GameState) -> bool:
    return bool(state.connected and state.is_hex and not state.in_game
                and state.phase == "ChampSelect" and state.queue_id in HEX_QUEUES)


def ready(state: GameState) -> bool:
    return bool(selecting(state) and state.game_id and state.draft_room
                and report_size_ok(state, len(state.draft_seats)))


def _player(seat):
    # Only match an anonymous slot to its own seat, never to a previous player.
    return (seat.puuid, seat.summoner_id, None if seat.puuid or seat.summoner_id else seat.cell)


def same_team(first: GameState, now: GameState) -> bool:
    if not ready(first) or not ready(now):
        return False
    if (first.game_root, first.queue_id, first.custom_game) != (now.game_root, now.queue_id, now.custom_game):
        return False
    if first.game_id != now.game_id and not (
            first.game_id.startswith("local-") and now.game_id.startswith("local-")):
        return False
    if now.draft_room != first.draft_room:
        return False
    return {_player(p) for p in first.draft_seats} == {_player(p) for p in now.draft_seats}


def format_report(state: GameState, rows: list[Stats | None], store, limit: int) -> str:
    """Use the same history window for the overall and current-champion records."""
    if not ready(state) or len(rows) != len(state.draft_seats) or limit not in SAMPLES:
        raise ValueError("选人数据不完整")
    heroes, ranks = store.heroes(), store.hero_rank()
    titles = labels(rows)
    basis = f" · 称号按{method(rows)}评定" if any(titles) else ""
    if len(rows) == 1:
        basis = " · 单人不分档"
    lines = [f"【海克斯选人】海克斯匹配近期最多{limit}场{basis}"]
    for floor, (seat, stats, title) in enumerate(zip(state.draft_seats, rows, titles), 1):
        hid = seat.hero
        name = heroes.get(hid, {}).get("name", "")
        if not isinstance(name, str) or not re.fullmatch(r"[\w·'’ .-]{1,24}", name):
            name = "未知英雄" if hid else "待选择"
        rate = ranks.get(hid, {}).get("win")
        official = percent(rate) if type(rate) in (float, int) and 0 <= rate <= 1 else "—"
        text = f"{floor}楼 {title} " if title else f"{floor}楼 "
        if stats:
            text += f"{stats.games}场 胜率{stats.wins/stats.games:.1%} KDA{stats.kda:.2f}"
            won, played = stats.hero_counts(hid)
            record = f"个人{won}胜/{played}场" if played else "个人0场"
        else:
            text += "战绩暂缺"
            record = "个人—"
        lines.append(text + (f" | {name} {record} | 腾讯101胜率{official}" if hid else " | 待选英雄"))
    if len(rows) == 5:
        summary, advice = analyze([seat.hero for seat in state.draft_seats], store)
        lines.extend(["阵容分析：" + summary, "搭配建议：" + advice])
    return "\n".join(lines)


def chat_line(state, rows, store, limit):
    """Send one complete report with one line per seat. Keep champion details local."""
    if not ready(state) or len(rows) != len(state.draft_seats) or limit not in SAMPLES:
        raise ValueError("选人数据不完整")
    body = format_lines(rows, limit)
    if len(body) > DRAFT_CHAT_LIMIT:
        raise ValueError("选人简报过长")
    return body


def _one_history(client, seat, queue_id, limit, active, *, opponent=False, return_status=False):
    if not (seat.puuid or seat.summoner_id):
        return (None, "missing") if return_status else None
    games = []
    status = "empty"
    try:
        history = client.opponent_history if opponent else client.draft_history
        for account, page in history(seat, active):
            games.extend(g for g in page if isinstance(g, dict) and not g.get("isCustomGame")
                         and str(g.get("gameType", "")).upper() not in ("CUSTOM", "CUSTOM_GAME"))
            if len(games) >= limit:
                result = summarize(games, puuid=account, summoner_id=seat.summoner_id,
                                   queue_id=queue_id, limit=limit)
                if result and result.games == limit:
                    return (result, "ok") if return_status else result
        status = "empty"
    except _LCUError:
        # Preserve verified pages when a later page is unavailable.
        status = "unavailable"
    if not games:
        result = None
    else:
        result = summarize(games, puuid=account, summoner_id=seat.summoner_id,
                           queue_id=queue_id, limit=limit)
        if result:
            status = "ok"
    return (result, status) if return_status else result


def send_coach(initial, store, active, *, client_factory=GameClient):
    """A single manual request. Read the current lineup, never look up players or schedule retries."""
    from .coach import format_coach

    if not ready(initial) or not active():
        return Result(WAITING)
    client = client_factory(initial.game_root)
    deadline = time.monotonic() + 6

    def current():
        return active() and time.monotonic() < deadline

    try:
        latest = client.poll()
        if not current() or not same_team(initial, latest) or latest.draft_seats != initial.draft_seats:
            return Result(STALE)
        room = client.draft_conversation()
        if not room:
            return Result(WAITING)
        try:
            text = format_coach([s.hero for s in latest.draft_seats], store, draft=True, bench=latest.bench_ids)
        except ValueError as error:
            return Result(str(error))
        receipt = client.post_draft_report(room, text, current, coach=True)
        if receipt == "retained":
            return Result("本机队聊已核对到阵容建议", text, receipt=receipt)
        return Result("未能确认阵容建议是否保留，请查看队聊", text, True, receipt=receipt)
    except DraftChanged:
        return Result(STALE)
    except DraftUncertain:
        return Result("发送结果不确定，请查看队聊。不会自动重发。", uncertain=True)
    except _LCUError:
        return Result("未能发送阵容建议，请稍后再试")
    finally:
        client.close()


def send_report(initial, store, limit, active, *, client_factory=GameClient):
    """Run outside the UI and polling threads. Never retry a message POST."""
    if not ready(initial) or not active() or limit not in SAMPLES:
        return Result(STALE)
    client = client_factory(initial.game_root)
    deadline = time.monotonic() + 12

    def current():
        return active() and time.monotonic() < deadline

    try:
        first = client.poll()
        if not current() or not same_team(initial, first):
            return Result(STALE)
        room = client.draft_conversation()
        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=5, thread_name_prefix="draft-history") as pool:
            jobs = {_player(seat): pool.submit(_one_history, client, seat, HISTORY_QUEUE, limit, current)
                    for seat in first.draft_seats}
            for player, job in jobs.items():
                results[player] = job.result()
        if not current():
            return Result("选人已变化或战绩查询超时，未发送简报。")
        # If the chat is still joining, retry *discovery only*. Never post to a
        # new room after a dodge, or fall back to a lobby / private conversation.
        for _ in range(6):
            if room or not current():
                break
            time.sleep(.35)
            room = client.draft_conversation()
        if not room:
            return Result(WAITING)
        latest = client.poll()
        if not current() or not same_team(first, latest) or not same_team(initial, latest):
            return Result(STALE)
        stats = [results[_player(seat)] for seat in latest.draft_seats]
        detail = format_report(latest, stats, store, limit)
        text = chat_line(latest, stats, store, limit)
        valid = sum(row is not None for row in stats)
        meta = dict(detail=detail, roster=latest.draft_seats, valid_count=valid)
        note = ""
        if len(stats) > 1:
            if valid < 2:
                note = f" 有效战绩 {valid}/{len(stats)}，不足两人未分档。"
            elif valid < len(stats):
                note = f" {valid} 人已分档，{len(stats)-valid} 人战绩暂缺。"
            else:
                note = f" {valid} 人已分档。"
        try:
            receipt = client.post_draft_report(room, text, current)
        except DraftChanged:
            return Result(STALE)
        except DraftUncertain:
            return Result("发送结果不确定，请查看队聊。不会自动重发。", uncertain=True,
                          receipt="uncertain", **meta)
        except _LCUError:
            return Result("客户端未接受选人简报，未发送。", receipt="rejected", **meta)
        if receipt == "missing":
            return Result("未查到刚发的简报，请查看队聊。不会自动重发。" + note, text, True,
                          receipt="missing", **meta)
        if receipt != "retained":
            return Result("未能确认简报是否保留，请查看选人队聊。" + note, text, True,
                          receipt="unconfirmed", **meta)
        return Result("本机队聊中已核对到本条简报。" + note, text, receipt="retained", **meta)
    except _LCUError:
        return Result("无法确认当前选人队聊，未发送简报。")
    finally:
        client.close()
