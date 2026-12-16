"""Synthetic native match summaries. No client, network, or account data."""
import pytest

from haikesi.draft_stats import Stats, labels, method, summarize


def history(gid=1, *, win=True, champ=115, queue=2400, count=1, **stats):
    people = []
    identities = []
    for n in range(1, count+1):
        blue = n <= max(1, count//2)
        values = dict(kills=8, assists=6, deaths=4, win=win if blue else not win)
        if n == 1:
            values.update(stats)
        people.append(dict(participantId=n, teamId=100 if blue else 200,
                           championId=champ if n == 1 else 30+n, stats=values))
        identities.append(dict(participantId=n, player=dict(puuid=f"test-{n}", summonerId=100+n)))
    return dict(gameId=gid, queueId=queue, gameMode="KIWI", gameDuration=800,
                participantIdentities=identities[::-1], participants=people)


def summary(*games, puuid="test-1", sid="101", queue=2400, limit=50):
    return summarize(list(games), puuid=puuid, summoner_id=sid, queue_id=queue, limit=limit)


def test_native_summary_same_queue_totals_and_hero_sample():
    stats = summary(history(25, queue=450), history(23, count=4),
                    history("23"), history(10, win=False, kills=4, assists=8, deaths=2),
                    history(9, champ=164, kills=1, assists=11, deaths=0), history(8, win=False), limit=3)
    assert stats.games == 3 and stats.wins == 2 and stats.score is None
    assert stats.kda == pytest.approx((14 + 12 + 12) / 6)
    assert stats.hero_counts(115) == (1, 2)
    assert stats.hero_counts("164") == (1, 1)
    assert stats.hero_counts("157") == (0, 0)
    assert "test-1" not in repr(stats)
    assert summary(history(queue="2410", deaths=0), queue=2410).kda == 14
    assert summary(history(queue=2410)) is None


def test_match_limits_use_recent_valid_rows():
    data = [history(i, win=i <= 10) for i in range(1, 110)]
    for limit in (20, 50, 100):
        stats = summary(*data, limit=limit)
        assert (stats.games, stats.wins) == (limit, 10)
    assert summary(*data, limit=0) is None
    assert summary(*data).games == 50


def test_join_identity_with_player_not_position_or_name():
    item = history(count=10)
    item["participants"].reverse()
    item["participants"][3]["stats"]["kills"] = 90
    assert summary(item, puuid="", sid=101).hero_counts(115) == (1, 1)
    assert summary(item, sid="").kda == 3.5
    assert summary(item, puuid="other") is None
    assert summary(item, sid="108") is None
    assert summary(item, puuid="", sid="") is None
    item["participantIdentities"][3]["player"] = {"puuid": "test-1"}
    assert summary(item) is None
    item = history()
    item["participants"].append(item["participants"][0])
    assert summary(item) is None
    item = history(count=2)
    item["participantIdentities"][0]["participantId"] = 1
    assert summary(item) is None
    item = history()
    item["participants"][0]["puuid"] = "not-the-same-player"
    assert summary(item) is None


def test_direct_participant_without_identity_list_requires_explicit_match():
    item = history()
    item.pop("participantIdentities")
    assert summary(item) is None
    p = item["participants"][0]
    p.update(puuid="test-1", **p.pop("stats"))
    assert summary(item).hero_counts("115") == (1, 1)


@pytest.mark.parametrize("update", [
    {"isRemake": True}, {"gameDuration": 299}, {"gameDuration": False},
    {"endOfGameResult": "Abort_AntiCheat"}, {"participants": "invalid"},
    {"participantIdentities": [None]}, {"participants": [None]}, {"queueId": True},
])
def test_skip_unusable_rows(update):
    assert summary(None, history() | update, {}) is None


@pytest.mark.parametrize("traits", [
    dict(gameEndedInEarlySurrender=True), dict(teamEarlySurrendered=True),
    dict(challenges=dict(hadAfkTeammate=1)), dict(timePlayed=149),
    dict(kills=True), dict(deaths=-1), dict(assists=None), dict(win="false"),
])
def test_skip_remakes_and_bad_counters(traits):
    assert summary(history(**traits)) is None


def test_afk_flags_only_apply_to_the_affected_team():
    item = history(count=10)
    item["participants"][-1]["stats"]["challenges"] = {"hadAfkTeammate": 1}
    assert summary(item).games == 1
    item["participants"][2]["stats"]["challenges"] = {"hadAfkTeammate": 1}
    assert summary(item) is None


def test_kiwi_score_symmetry_and_recency():
    # All ten participants contribute equally. Only the result distinguishes them.
    win = history(1, count=10)
    loss = history(2, count=10, win=False)
    assert summary(win).score == 2575 and summary(loss).score == 2425
    assert summary(win, loss).score > 2500 > summary(loss, win).score
    assert summary(history(count=5)).score is None
    assert summary(win | {"gameMode": "ARAM"}).score is None
    assert summary(history(count=10, totalDamageDealtToChampions=20_000)).score > summary(win).score
    assert summary(history(count=10, totalDamageTaken=30_000)).score > summary(win).score
    assert summary(history(count=10, timeCCingOthers=100)).score > summary(win).score


def test_all_five_titles_keep_floor_order_and_use_scores_when_comparable():
    rows = [Stats(50, 25, 4.0, s) for s in [2000, 3200, 2800, 3200, 2400]]
    assert method(rows) == "海斗分"
    assert labels(rows) == ["🐂 纯牛马", "🦄 千里马", "🐎 中等马", "🏇 上等马", "🐴 下等马"]
    rows[2] = Stats(10, 8, 1.5)
    rows[4] = Stats(10, 5, 6, 1900)
    assert method(rows) == "胜率与KDA"
    assert labels(rows) == ["🐎 中等马", "🐴 下等马", "🦄 千里马", "🐂 纯牛马", "🏇 上等马"]


def test_hidden_or_missing_records_never_ranked():
    a, b = Stats(10, 2, 2, 2000), Stats(7, 7, 5, 3200)
    assert labels([None, b, None]) == ["", "", ""]
    assert labels([None] * 5) == [""] * 5
    assert labels([]) == []
    assert method([a, None, b]) == "海斗分"
    assert labels([a, None, b, None, None]) == ["🏇 上等马", "", "🦄 千里马", "", ""]
