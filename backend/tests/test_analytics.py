"""The numbers the app shows, checked against games small enough to do by hand."""

import copy
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import analytics

ME = "me"


def timeline_payloads(my_gold, enemy_gold, won=True, events=(), positions=None):
    """A 1v1 with one frame a minute, holding only what the analysis reads."""
    frames = []
    for minute, (mine, theirs) in enumerate(zip(my_gold, enemy_gold)):
        me = {"totalGold": mine, "level": minute + 1}
        if positions:
            me["position"] = dict(zip("xy", positions[minute]))
        frames.append({
            "timestamp": minute * 60_000,
            "participantFrames": {"1": me, "2": {"totalGold": theirs}},
            "events": [],
        })
    frames[-1]["events"] = list(events)
    timeline = {"info": {
        "participants": [{"participantId": 1, "puuid": ME}, {"participantId": 2, "puuid": "foe"}],
        "frames": frames,
    }}
    match = {"info": {"gameDuration": len(frames) * 60, "participants": [
        {"puuid": ME, "teamId": 100, "win": won},
        {"puuid": "foe", "teamId": 200, "win": not won},
    ]}}
    return timeline, match


def analyse(*args, **kwargs):
    return analytics.analyse_timeline(*timeline_payloads(*args, **kwargs), ME)


def row(**values):
    base = dict(
        id="M1", puuid=ME, game_mode="CLASSIC", duration=1800, win=True,
        timestamp=int(datetime(2026, 5, 10, tzinfo=timezone.utc).timestamp() * 1000),
        role="JUNGLE", champion="Vi", kills=5, deaths=2, assists=5, damage=20_000,
        damage_taken=1, gold=10_000, cs=30, neutral_cs=150, vision=30,
        team_kills=20, team_damage=80_000, team_gold=50_000, team_vision=120,
    )
    return SimpleNamespace(**{**base, **values})


# Consistency ---------------------------------------------------------------

def test_an_unmoving_gold_difference_is_fully_consistent():
    assert analytics.consistency_score([300, 300, 300]) == 100


def test_ordinary_games_no_longer_all_score_zero():
    # Swings of 600 gold either way: a normal game. The old formula divided
    # the variance by 100 and gave 0 to anything swinging more than 100 gold.
    assert analytics.consistency_score([-600, 600]) == pytest.approx(60)


def test_consistency_stops_at_zero():
    assert analytics.consistency_score([-9000, 9000]) == 0
    assert analytics.consistency_score([]) == 0


# How the game went ----------------------------------------------------------

@pytest.mark.parametrize("early, won, expected", [
    (400, True, "dominated"),
    (400, False, "throw"),
    (-400, True, "comeback"),
    (-400, False, "fell_behind"),
    (50, True, "neutral"),
    (-50, False, "neutral"),
])
def test_games_are_named_by_the_real_result(early, won, expected):
    assert analytics.classify_game(early, won) == expected


def test_a_loss_with_a_gold_lead_is_a_throw_not_a_win():
    result = analyse([500, 1200, 2400], [500, 700, 900], won=False)
    assert result["comeback_type"] == "throw"


# One timeline ---------------------------------------------------------------

def test_gold_swings_are_measured_against_the_enemy_average():
    result = analyse([500, 1000, 1500, 2600], [500, 900, 1700, 2000])
    # Differences by minute: 0, 100, -200, 600
    assert result["biggest_spike"] == 800
    assert result["biggest_throw"] == -300
    assert result["early_dominance_score"] == 125


def test_levels_are_timed_at_the_first_frame_that_shows_them():
    result = analyse([500] * 12, [500] * 12)
    assert result["level_6_timestamp"] == 5 * 60_000
    assert result["level_11_timestamp"] == 10 * 60_000
    assert result["level_16_timestamp"] is None


def test_only_the_players_kills_and_the_teams_objectives_count():
    result = analyse([500, 900], [500, 900], events=[
        {"type": "CHAMPION_KILL", "killerId": 1, "position": {"x": 0, "y": 40}},
        {"type": "CHAMPION_KILL", "killerId": 2, "position": {"x": 9, "y": 9}},
        {"type": "ELITE_MONSTER_KILL", "killerId": 1, "monsterType": "BARON_NASHOR"},
        {"type": "ELITE_MONSTER_KILL", "killerId": 2, "monsterType": "DRAGON"},
        {"type": "BUILDING_KILL", "killerId": 1, "buildingType": "TOWER_BUILDING"},
        # Minions took it: killer 0 is nobody.
        {"type": "BUILDING_KILL", "killerId": 0, "buildingType": "TOWER_BUILDING"},
    ])
    assert result["kill_positions"] == [{"x": 0, "y": 40}]
    assert result["objective_presence"] == {
        "dragon": 0, "baron": 1, "herald": 0, "tower": 1, "inhibitor": 0,
    }


def test_roaming_counts_long_moves_per_ten_frames():
    result = analyse([1] * 4, [1] * 4, positions=[(0, 0), (5000, 0), (5100, 0), (0, 0)])
    assert result["roam_score"] == 5  # 2 long moves in 4 frames


@pytest.mark.parametrize("timeline, match", [
    ({}, {}),
    ({"info": {"participants": [], "frames": []}}, {"info": {"participants": []}}),
])
def test_incomplete_payloads_are_skipped(timeline, match):
    assert analytics.analyse_timeline(timeline, match, ME) is None


# Match rows -----------------------------------------------------------------

def test_team_totals_and_objectives_come_from_the_players_team(sample_games):
    match_id, match, _ = sample_games[0]
    puuid = "other-7"
    team = [p for p in match["info"]["participants"] if p["teamId"] == 200]
    result = analytics.match_row(match_id, match, puuid)
    assert result["team_kills"] == sum(p["kills"] for p in team)
    red = next(t for t in match["info"]["teams"] if t["teamId"] == 200)
    assert result["towers"] == red["objectives"]["tower"]["kills"]


def test_modes_without_positions_are_stored_as_unknown(sample_games):
    match = copy.deepcopy(sample_games[0][1])
    for participant in match["info"]["participants"]:
        participant["teamPosition"] = ""
    assert analytics.match_row("M", match, "other-7")["role"] == "UNKNOWN"


def test_a_match_without_the_player_gives_no_row(sample_games):
    assert analytics.match_row("M", sample_games[0][1], "stranger") is None


# Summaries ------------------------------------------------------------------

def test_summary_of_two_games():
    summary = analytics.summarise_matches([
        row(),
        row(id="M2", win=False, kills=1, deaths=0, assists=2, role="", champion="Ahri"),
    ])
    assert summary["record"] == {
        "total_matches": 2, "total_wins": 1, "total_losses": 1, "win_rate": "50.00",
    }
    assert summary["core_averages"] == {
        "kills": 3, "deaths": 1, "assists": 3.5, "cs_per_min": 6,
    }
    # 10 of 20 kills, then 3 of 20.
    assert summary["impact_stats"]["kill_participation"] == 32.5
    assert summary["role_distribution"] == {"JUNGLE": 1, "UNKNOWN": 1}
    assert summary["extreme_games"]["best_kda_game"]["match_id"] == "M1"
    assert summary["monthly_stats"]["2026-05"]["winrate"] == 50


def test_games_with_no_team_kills_or_length_do_not_divide_by_zero():
    summary = analytics.summarise_matches([
        row(duration=0, team_kills=0, team_damage=0, team_gold=0, team_vision=0)
    ])
    assert summary["impact_stats"]["kill_participation"] == 0
    assert summary["core_averages"]["cs_per_min"] == 0


def test_months_are_in_utc():
    late = datetime(2026, 1, 31, 23, 30, tzinfo=timezone.utc).timestamp() * 1000
    summary = analytics.summarise_matches([row(timestamp=int(late))])
    assert list(summary["monthly_stats"]) == ["2026-01"]


def test_timeline_summary_labels_and_totals():
    def summary_row(match_id, **values):
        base = dict(
            match_id=match_id, early_dominance_score=300.0, midgame_swing_score=400.0,
            consistency_score=80.0, roam_score=1.0, biggest_spike=500.0,
            biggest_throw=-200.0, level_6_timestamp=360_000, level_11_timestamp=None,
            level_16_timestamp=None, kill_positions=[{"x": 1, "y": 2}],
            objective_presence={"dragon": 2}, comeback_type="dominated",
        )
        return SimpleNamespace(**{**base, **values})

    rows = [summary_row("A"), summary_row("B", comeback_type="throw", biggest_throw=-900.0)]
    summary = analytics.summarise_timelines(rows)

    assert summary["playstyle_identity"] == {
        "early_game": "strong early", "consistency": "stable",
        "roaming": "lane anchored", "risk_profile": "high risk",
    }
    assert summary["comeback_pattern"]["throws"] == 1
    assert summary["average_insights"]["avg_level6_time"] == 360
    assert summary["average_insights"]["avg_level11_time"] == 0
    assert summary["heatmap"]["objectives"]["dragon"] == 4
    assert summary["most_extreme_games"]["worst_throw_game"]["match_id"] == "B"
    # Summarising must not change the stored rows.
    assert rows[0].kill_positions == [{"x": 1, "y": 2}]
