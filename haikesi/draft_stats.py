"""Aggregate the local client's visible match history without retaining player IDs.

Player ranking follows the published Sona KIWI score model (WJZ-P/sona,
f820bd0, src/lib/hex-mayhem-score.ts). It has no effect on augment ratings.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from math import sqrt, tanh
from statistics import fmean, pstdev


_TITLES = ("🦄 千里马", "🏇 上等马", "🐎 中等马", "🐴 下等马", "🐂 纯牛马")


@dataclass(frozen=True)
class Stats:
    games: int
    wins: int
    kda: float
    score: int | None = None
    heroes: dict[str, tuple[int, int]] = field(default_factory=dict)

    def hero_counts(self, hero_id: str) -> tuple[int, int]:
        """Wins and appearances with this champion in the same recent sample."""
        return self.heroes.get(str(hero_id), (0, 0))


def method(rows: list[Stats | None]) -> str:
    valid = [s for s in rows if s and s.games > 0]
    return "海斗分" if valid and all(s.score is not None for s in valid) else "胜率与KDA"


def labels(rows: list[Stats | None]) -> list[str]:
    """Assign titles in descending rank, preserving seat order for exact ties."""
    result = [""] * len(rows)
    ranked = [(i, s) for i, s in enumerate(rows) if s and s.games > 0]
    if len(ranked) >= 2:
        if method(rows) == "海斗分":
            ranked.sort(key=lambda item: item[1].score, reverse=True)
        else:
            ranked.sort(key=lambda item: (item[1].wins / item[1].games, item[1].kda), reverse=True)
        for (i, _), title in zip(ranked, _TITLES):
            result[i] = title
    return result


def _id(value) -> str:
    if type(value) is int and 0 < value < 10**20:
        return str(value)
    if (isinstance(value, str) and 0 < len(value) <= 20 and value[0] != "0"
            and value.isascii() and value.isdigit()):
        return value
    return ""


def _player(game, participants, puuid, sid):
    """Join by participantId, never by row position, champion or display name."""
    identities = game.get("participantIdentities", [])
    if not isinstance(identities, list) or len(identities) > 20:
        return None
    candidates = []
    for row in identities or participants:
        if not isinstance(row, dict):
            continue
        player = row.get("player", row)
        if not isinstance(player, dict):
            continue
        p, s = player.get("puuid"), _id(player.get("summonerId"))
        if (puuid and p == puuid) or (sid and s == sid):
            if (puuid and p and p != puuid) or (sid and s and s != sid):
                return None
            candidates.append(row)
    if len(candidates) != 1:
        return None
    if not identities:
        return candidates[0]
    key = _id(candidates[0].get("participantId"))
    if not key or sum(_id(r.get("participantId")) == key for r in identities if isinstance(r, dict)) != 1:
        return None
    matches = [p for p in participants if _id(p.get("participantId")) == key]
    if len(matches) != 1:
        return None
    matched = matches[0]
    direct_sid = _id(matched.get("summonerId"))
    if ((puuid and matched.get("puuid") and matched["puuid"] != puuid)
            or (sid and direct_sid and direct_sid != sid)):
        return None
    return matched


def _figures(player):
    stats = player.get("stats", player)
    return stats if isinstance(stats, dict) else {}


def _afk(player):
    stats = _figures(player)
    extra = stats.get("challenges", player.get("challenges"))
    return (stats.get("hadAfkTeammate") == 1 or
            isinstance(extra, dict) and extra.get("hadAfkTeammate") == 1)


def _valid_counts(stats):
    return all(type(stats.get(k)) is int and 0 <= stats[k] < 100_000
               for k in ("kills", "deaths", "assists"))


def _ratio(value, base):
    if base <= 0:
        return .5
    power = (value / base) ** 1.6
    return power / (1 + power)


def _metrics(stats):
    def metric(k):
        v = stats.get(k)
        return v if type(v) in (float, int) and 0 <= v <= 10**12 else 0

    deaths = stats["deaths"]
    assists_and_kills = stats["kills"] + stats["assists"]
    return (metric("totalDamageDealtToChampions"),
            (metric("totalDamageTaken") + metric("damageSelfMitigated")) / sqrt(1 + deaths),
            assists_and_kills, deaths + 1, metric("damageDealtToTurrets"),
            assists_and_kills / max(1, deaths), metric("timeCCingOthers"),
            metric("totalHealsOnTeammates") + metric("totalDamageShieldedOnTeammates"))


def _performance(participants, player):
    """Compare contributions with teammates, then standardize over the lobby."""
    if len(participants) < 6 or not all(_valid_counts(_figures(p)) for p in participants):
        return None
    sides = [_id(p.get("teamId")) for p in participants]
    if "" in sides or len(set(sides)) != 2:
        return None
    values = [_metrics(_figures(p)) for p in participants]
    kda_avg, cc_avg = (fmean(v[i] for v in values) for i in (5, 6))
    teams = {}
    for team in set(sides):
        team_values = [v for v, side in zip(values, sides) if side == team]
        teams[team] = [fmean(col) for col in zip(*team_values)]
    scores = []
    for side, row in zip(sides, values):
        damage, tank, involved, deaths, turrets, kda, cc, aid = row
        means = teams[side]
        utility = .7 * _ratio(aid, .4 * means[0]) + .3 * _ratio(cc, cc_avg)
        low, mid, high = sorted((_ratio(damage, means[0]), _ratio(tank, means[1]), utility))
        contribution = .6 * high + .28 * mid + .12 * low
        scores.append(.42 * contribution + .22 * _ratio(involved, means[2])
                      + .2 * _ratio(means[3], deaths) + .1 * _ratio(kda, kda_avg)
                      + .06 * _ratio(turrets, means[4]))
    own = next(s for s, p in zip(scores, participants) if p is player)
    relative = (own - fmean(scores)) / max(.04, pstdev(scores))
    return min(2.5, max(-2.5, relative)) + (.3 if _figures(player)["win"] else -.3)


def _score(results):
    if not results:
        return None
    # A 12-match half-life, five neutral prior games and a 1000–4000 scale.
    weights = [2 ** (-index / 12) for index in range(len(results))]
    average = fmean(results, weights=weights) * len(results) / (len(results) + 5)
    return int(2500.5 + 1500 * tanh(average))


def summarize(games: list[dict], *, puuid: str, summoner_id: str,
              queue_id: int, limit: int = 50) -> Stats | None:
    """Reduce newest-first native games.games rows to at most limit valid games."""
    sid, queue = _id(summoner_id), _id(queue_id)
    puuid = puuid.strip() if isinstance(puuid, str) else ""
    if (not isinstance(games, list) or not queue or not (puuid or sid)
            or type(limit) is not int or limit <= 0):
        return None
    seen, results, heroes = set(), [], {}
    n = wins = involved = deaths = 0
    for game in games:
        if not isinstance(game, dict) or _id(game.get("queueId")) != queue:
            continue
        gid = _id(game.get("gameId"))
        members = game.get("participants")
        if (gid in seen or not isinstance(members, list) or not 1 <= len(members) <= 20
                or not all(isinstance(p, dict) for p in members)):
            continue
        player = _player(game, members, puuid, sid)
        if player is None:
            continue
        stats = _figures(player)
        duration = stats.get("timePlayed") or game.get("gameDuration")
        if duration is not None and (type(duration) not in (int, float) or not 300 <= duration <= 86400):
            continue
        if (not _valid_counts(stats) or type(stats.get("win")) is not bool
                or stats.get("gameEndedInEarlySurrender") or stats.get("teamEarlySurrendered")
                or game.get("isRemake") or str(game.get("endOfGameResult", "")).lower().startswith(("abort", "remake"))):
            continue
        side = _id(player.get("teamId"))
        if _afk(player) or any(_afk(p) for p in members if side and _id(p.get("teamId")) == side):
            continue
        if gid:
            seen.add(gid)
        n += 1
        wins += stats["win"]
        involved += stats["kills"] + stats["assists"]
        deaths += stats["deaths"]
        hero = _id(player.get("championId"))
        if hero:
            w, count = heroes.get(hero, (0, 0))
            heroes[hero] = w + stats["win"], count + 1
        if duration and str(game.get("gameMode", "")).upper() == "KIWI":
            value = _performance(members, player)
            if value is not None:
                results.append(value)
        if n >= min(limit, 100):
            break
    if not n:
        return None
    return Stats(n, wins, involved / max(1, deaths), _score(results), heroes)
