"""Player analytics, kept free of Flask, the database and the network.

Everything here takes plain values and returns plain values, so the numbers
the app shows can be tested directly. ``app.py`` does the fetching and storing.

Two kinds of input:

* *match rows*: objects with the ``Match`` columns (``kills``, ``team_gold``...)
* *Riot payloads*: the JSON bodies of Match-V5 ``/matches/{id}`` and
  ``/matches/{id}/timeline``
"""

from collections import defaultdict
from datetime import datetime, timezone

# Bump when analyse_timeline() changes meaning. Stored summaries with an older
# version are analysed again the next time that player is processed.
ANALYSIS_VERSION = 2

MINUTE_MS = 60_000

# Standard deviation of the gold difference, in gold, that scores 0 out of 100
# for consistency. 0 gold scores 100, and the scale between is linear.
CONSISTENCY_ZERO_STDEV = 1500

# Average gold difference in the first 10 minutes that counts as being ahead
# or behind, both for one game and for a player's average.
EARLY_LEAD_GOLD = 100

# Map units between two frames (one minute apart) that count as a roam.
ROAM_DISTANCE = 3000

OBJECTIVES = ("dragon", "baron", "herald", "tower", "inhibitor")


# --------------------------------------------------------------------------
# Riot payloads -> stored rows
# --------------------------------------------------------------------------

def match_row(match_id, payload, puuid):
    """Turn a Match-V5 match body into a ``match`` row for one player.

    Returns ``None`` when the player is not in the match.
    """
    info = payload.get("info", {})
    participants = info.get("participants", [])
    me = next((p for p in participants if p.get("puuid") == puuid), None)
    if me is None:
        return None

    team = [p for p in participants if p.get("teamId") == me.get("teamId")]
    team_record = next(
        (t for t in info.get("teams", []) if t.get("teamId") == me.get("teamId")), {}
    )
    objectives = team_record.get("objectives", {})

    def taken(name):
        return objectives.get(name, {}).get("kills", 0)

    def team_total(key):
        return sum(p.get(key, 0) for p in team)

    return {
        "id": match_id,
        "puuid": puuid,
        "game_mode": info.get("gameMode") or "UNKNOWN",
        "duration": info.get("gameDuration", 0),
        "win": me.get("win", False),
        "timestamp": info.get("gameStartTimestamp", 0),
        # Riot sends "" rather than omitting the field for modes without
        # positions, such as ARAM.
        "role": me.get("teamPosition") or "UNKNOWN",
        "champion": me.get("championName") or "Unknown",
        "kills": me.get("kills", 0),
        "deaths": me.get("deaths", 0),
        "assists": me.get("assists", 0),
        "damage": me.get("totalDamageDealtToChampions", 0),
        "damage_taken": me.get("totalDamageTaken", 0),
        "time_dead": me.get("totalTimeSpentDead", 0),
        "gold": me.get("goldEarned", 0),
        "cs": me.get("totalMinionsKilled", 0),
        "neutral_cs": me.get("neutralMinionsKilled", 0),
        "enemy_jungle_cs": me.get("totalEnemyJungleMinionsKilled", 0),
        "ally_jungle_cs": me.get("totalAllyJungleMinionsKilled", 0),
        "vision": me.get("visionScore", 0),
        "wards_placed": me.get("wardsPlaced", 0),
        "wards_killed": me.get("wardsKilled", 0),
        "dragons": taken("dragon"),
        "barons": taken("baron"),
        "heralds": taken("riftHerald"),
        "towers": taken("tower"),
        "inhibitors": taken("inhibitor"),
        "team_kills": team_total("kills"),
        "team_damage": team_total("totalDamageDealtToChampions"),
        "team_gold": team_total("goldEarned"),
        "team_vision": team_total("visionScore"),
    }


def consistency_score(gold_diffs):
    """0 to 100, where 100 is a gold difference that never moves."""
    if not gold_diffs:
        return 0.0
    mean = sum(gold_diffs) / len(gold_diffs)
    variance = sum((d - mean) ** 2 for d in gold_diffs) / len(gold_diffs)
    return max(0.0, 100 - variance ** 0.5 / CONSISTENCY_ZERO_STDEV * 100)


def classify_game(early_dominance, won):
    """Name how the game went, from the early gold lead and the real result."""
    if early_dominance > EARLY_LEAD_GOLD:
        return "dominated" if won else "throw"
    if early_dominance < -EARLY_LEAD_GOLD:
        return "comeback" if won else "fell_behind"
    return "neutral"


def analyse_timeline(timeline, match, puuid):
    """Summarise one game's minute-by-minute timeline for one player.

    ``match`` is the Match-V5 body of the same game, needed for teams and the
    result. The gold difference is the player's total gold minus the average
    of the enemy team, once a minute.

    Returns ``None`` when the payloads do not hold enough to analyse.
    """
    info = timeline.get("info", {})
    puuid_by_pid = {
        p["participantId"]: p["puuid"] for p in info.get("participants", [])
    }
    my_pid = next((pid for pid, p in puuid_by_pid.items() if p == puuid), None)

    match_info = match.get("info", {})
    participants = {p.get("puuid"): p for p in match_info.get("participants", [])}
    me = participants.get(puuid)
    if my_pid is None or me is None:
        return None

    my_team = me.get("teamId")
    team_by_pid = {
        pid: participants.get(p, {}).get("teamId") for pid, p in puuid_by_pid.items()
    }
    enemy_pids = {
        pid for pid, team in team_by_pid.items() if team not in (None, my_team)
    }

    gold_diffs = []  # (timestamp in ms, gold difference)
    positions = []
    level_times = {6: None, 11: None, 16: None}
    kill_positions = []
    objectives = dict.fromkeys(OBJECTIVES, 0)

    for frame in info.get("frames", []):
        ts = frame.get("timestamp", 0)
        frames = frame.get("participantFrames") or {}
        mine = frames.get(str(my_pid))
        if mine:
            for milestone, reached in level_times.items():
                if reached is None and mine.get("level", 1) >= milestone:
                    level_times[milestone] = ts

            enemy_gold = [
                int(other.get("totalGold", 0))
                for pid, other in frames.items()
                if int(pid) in enemy_pids
            ]
            if enemy_gold:
                average = sum(enemy_gold) // len(enemy_gold)
                gold_diffs.append((ts, int(mine.get("totalGold", 0)) - average))

            position = _position(mine)
            if position:
                positions.append((position["x"], position["y"]))

        for event in frame.get("events", []):
            killer = event.get("killerId")
            if event.get("type") == "CHAMPION_KILL":
                position = _position(event)
                if killer == my_pid and position:
                    kill_positions.append(position)
            elif my_team is not None and team_by_pid.get(killer) == my_team:
                objective = _objective(event)
                if objective:
                    objectives[objective] += 1

    if not gold_diffs:
        return None

    diffs = [d for _, d in gold_diffs]
    early = [d for ts, d in gold_diffs if ts <= 10 * MINUTE_MS]
    mid = [d for ts, d in gold_diffs if 10 * MINUTE_MS < ts <= 20 * MINUTE_MS]
    changes = [b - a for a, b in zip(diffs, diffs[1:])]
    early_dominance = sum(early) / len(early) if early else 0

    return {
        "puuid": puuid,
        "early_dominance_score": round(early_dominance, 2),
        "midgame_swing_score": max(mid) - min(mid) if len(mid) > 1 else 0,
        "consistency_score": round(consistency_score(diffs), 2),
        "level_6_timestamp": level_times[6],
        "level_11_timestamp": level_times[11],
        "level_16_timestamp": level_times[16],
        "biggest_spike": max(changes, default=0),
        "biggest_throw": min(changes, default=0),
        "roam_score": round(_roam_score(positions), 2),
        "kill_positions": kill_positions,
        "objective_presence": objectives,
        "comeback_type": classify_game(early_dominance, bool(me.get("win"))),
        "duration": match_info.get("gameDuration", 0),
        "analysis_version": ANALYSIS_VERSION,
    }


def _position(source):
    position = source.get("position") or {}
    if position.get("x") is None or position.get("y") is None:
        return None
    return {"x": position["x"], "y": position["y"]}


def _objective(event):
    if event.get("type") == "ELITE_MONSTER_KILL":
        name = event.get("monsterType", "").lower()
        return next((o for o in ("dragon", "baron", "herald") if o in name), None)
    if event.get("type") == "BUILDING_KILL":
        name = event.get("buildingType", "").lower()
        return next((o for o in ("tower", "inhibitor") if o in name), None)
    return None


def _roam_score(positions):
    """Long moves between frames, per ten frames."""
    if len(positions) < 2:
        return 0
    moves = sum(
        ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5 > ROAM_DISTANCE
        for (x1, y1), (x2, y2) in zip(positions, positions[1:])
    )
    return moves / (len(positions) / 10)


# --------------------------------------------------------------------------
# Stored rows -> what the pages show
# --------------------------------------------------------------------------

def _ratio(part, whole):
    return part / whole if whole > 0 else 0


def _percent(total, count):
    return round(total / count * 100, 2)


def _role(match):
    # Rows stored before match_row() handled ARAM hold an empty role.
    return match.role or "UNKNOWN"


def _farm(match):
    return match.cs + match.neutral_cs


def _cs_per_min(match):
    return _ratio(_farm(match), match.duration / 60)


def _kda(match):
    takedowns = match.kills + match.assists
    return takedowns / match.deaths if match.deaths > 0 else takedowns


def _kill_participation(match):
    return _ratio(match.kills + match.assists, match.team_kills)


def _damage_share(match):
    return _ratio(match.damage, match.team_damage)


def _gold_share(match):
    return _ratio(match.gold, match.team_gold)


def _vision_share(match):
    return _ratio(match.vision, match.team_vision)


def summarise_matches(matches):
    """Everything ``/get-stats`` reports apart from who the player is.

    ``matches`` must not be empty.
    """
    total = len(matches)
    wins = sum(1 for m in matches if m.win)

    def average(value):
        return round(sum(value(m) for m in matches) / total, 2)

    by_role = _group(matches, _role)
    by_month = _group(matches, _month)
    champions = _count(matches, lambda m: m.champion)

    return {
        "record": {
            "total_matches": total,
            "total_wins": wins,
            "total_losses": total - wins,
            "win_rate": f"{wins / total * 100:.2f}",
        },
        "core_averages": {
            "kills": average(lambda m: m.kills),
            "deaths": average(lambda m: m.deaths),
            "assists": average(lambda m: m.assists),
            "cs_per_min": average(_cs_per_min),
        },
        "impact_stats": {
            "kill_participation": _percent(sum(map(_kill_participation, matches)), total),
            "damage_share": _percent(sum(map(_damage_share, matches)), total),
            "gold_share": _percent(sum(map(_gold_share, matches)), total),
            "vision_share": _percent(sum(map(_vision_share, matches)), total),
        },
        "role_distribution": {role: len(games) for role, games in by_role.items()},
        "role_performance": {
            role: _role_performance(games) for role, games in by_role.items()
        },
        "role_impact_stats": {
            role: _role_impact(games) for role, games in by_role.items()
        },
        "most_played_champion": max(champions, key=champions.get),
        "game_mode_distribution": _count(matches, lambda m: m.game_mode),
        "extreme_games": _extreme_games(matches),
        "monthly_stats": {month: _monthly(games) for month, games in by_month.items()},
        "monthly_roles": {
            month: _count(games, _role) for month, games in by_month.items()
        },
        "monthly_champions": {
            month: _count(games, lambda m: m.champion)
            for month, games in by_month.items()
        },
    }


def _group(items, key):
    groups = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return dict(groups)


def _count(items, key):
    return {name: len(group) for name, group in _group(items, key).items()}


def _month(match):
    # UTC, so the same game lands in the same month on every server.
    return datetime.fromtimestamp(match.timestamp / 1000, timezone.utc).strftime("%Y-%m")


def _role_performance(games):
    count = len(games)
    totals = {
        "kills": sum(m.kills for m in games),
        "deaths": sum(m.deaths for m in games),
        "assists": sum(m.assists for m in games),
        "damage": sum(m.damage for m in games),
        "cs": sum(_farm(m) for m in games),
    }
    return {
        **{f"avg_{name}": round(value / count, 2) for name, value in totals.items()},
        "avg_kp": _percent(sum(map(_kill_participation, games)), count),
    }


def _role_impact(games):
    count = len(games)
    return {
        "avg_damage_share": _percent(sum(map(_damage_share, games)), count),
        "avg_gold_share": _percent(sum(map(_gold_share, games)), count),
        "avg_vision_share": _percent(sum(map(_vision_share, games)), count),
        "avg_kp": _percent(sum(map(_kill_participation, games)), count),
    }


def _monthly(games):
    count = len(games)

    def average(value):
        return round(sum(value(m) for m in games) / count, 2)

    minutes = sum(m.duration for m in games) / 60
    return {
        "matches": count,
        "wins": sum(1 for m in games if m.win),
        "winrate": _percent(sum(1 for m in games if m.win), count),
        "avg_kills": average(lambda m: m.kills),
        "avg_deaths": average(lambda m: m.deaths),
        "avg_assists": average(lambda m: m.assists),
        "avg_cs_per_min": round(_ratio(sum(map(_farm, games)), minutes), 2),
        "avg_kp": _percent(sum(map(_kill_participation, games)), count),
        "avg_damage_share": _percent(sum(map(_damage_share, games)), count),
        "avg_gold_share": _percent(sum(map(_gold_share, games)), count),
    }


def _extreme_games(matches):
    def entry(match, **values):
        return {
            "match_id": match.id,
            "champion": match.champion,
            "role": _role(match),
            **values,
        }

    def kda_entry(match):
        return entry(
            match,
            kda=round(_kda(match), 2),
            kills=match.kills,
            deaths=match.deaths,
            assists=match.assists,
        )

    kills = max(matches, key=lambda m: m.kills)
    deaths = max(matches, key=lambda m: m.deaths)
    assists = max(matches, key=lambda m: m.assists)
    damage = max(matches, key=lambda m: m.damage)
    damage_taken = max(matches, key=lambda m: m.damage_taken)
    cs = max(matches, key=_farm)
    cs_rate = max(matches, key=_cs_per_min)
    fastest = min(matches, key=lambda m: m.duration)
    longest = max(matches, key=lambda m: m.duration)

    return {
        "highest_kill_game": entry(kills, kills=kills.kills),
        "highest_death_game": entry(deaths, deaths=deaths.deaths),
        "highest_assist_game": entry(assists, assists=assists.assists),
        "highest_damage_game": entry(damage, damage=damage.damage),
        "highest_damage_taken_game": entry(
            damage_taken, damage_taken=damage_taken.damage_taken
        ),
        "highest_cs_game": entry(cs, cs=_farm(cs)),
        "highest_cs_per_min_game": entry(
            cs_rate, cs_per_min=round(_cs_per_min(cs_rate), 2)
        ),
        "best_kda_game": kda_entry(max(matches, key=_kda)),
        "worst_kda_game": kda_entry(min(matches, key=_kda)),
        "fastest_game": entry(fastest, duration=fastest.duration),
        "longest_game": entry(longest, duration=longest.duration),
    }


def summarise_timelines(rows):
    """Everything ``/get-timeline-stats`` reports apart from the player.

    ``rows`` are stored timeline summaries and must not be empty.
    """
    total = len(rows)

    def average(field):
        return sum(getattr(r, field) or 0 for r in rows) / total

    def seconds_to(field):
        times = [getattr(r, field) for r in rows if getattr(r, field)]
        return round(sum(times) / len(times) / 1000, 2) if times else 0

    early = average("early_dominance_score")
    consistency = average("consistency_score")
    roaming = average("roam_score")
    spike = average("biggest_spike")
    throw = average("biggest_throw")

    objectives = dict.fromkeys(OBJECTIVES, 0)
    for row in rows:
        for name, count in (row.objective_presence or {}).items():
            if name in objectives:
                objectives[name] += count

    outcomes = _count(rows, lambda r: r.comeback_type)
    best = max(rows, key=lambda r: r.biggest_spike or 0)
    worst = min(rows, key=lambda r: r.biggest_throw or 0)

    return {
        "total_matches": total,
        "average_insights": {
            "early_dominance": round(early, 2),
            "midgame_swing": round(average("midgame_swing_score"), 2),
            "consistency_score": round(consistency, 2),
            "roam_score": round(roaming, 2),
            "biggest_spike": round(spike, 2),
            "biggest_throw": round(throw, 2),
            "avg_level6_time": seconds_to("level_6_timestamp"),
            "avg_level11_time": seconds_to("level_11_timestamp"),
            "avg_level16_time": seconds_to("level_16_timestamp"),
        },
        "playstyle_identity": {
            "early_game": _label(
                early, -EARLY_LEAD_GOLD, EARLY_LEAD_GOLD,
                "weak early", "neutral early", "strong early",
            ),
            "consistency": _label(
                consistency, 40, 70,
                "coinflip", "moderately consistent", "stable",
            ),
            "roaming": _label(
                roaming, 1.5, 3.5,
                "lane anchored", "moderate roamer", "heavy roamer",
            ),
            "risk_profile": "high impact" if spike > abs(throw) else "high risk",
        },
        "comeback_pattern": {
            "comeback_wins": outcomes.get("comeback", 0),
            "throws": outcomes.get("throw", 0),
            "dominant_wins": outcomes.get("dominated", 0),
            "fell_behind_losses": outcomes.get("fell_behind", 0),
            "neutral_games": outcomes.get("neutral", 0),
        },
        "heatmap": {
            "kill_positions": [p for r in rows for p in (r.kill_positions or [])],
            "objectives": objectives,
        },
        "most_extreme_games": {
            "best_spike_game": {
                "match_id": best.match_id,
                "spike": best.biggest_spike,
                "early_dominance": best.early_dominance_score,
                "comeback_type": best.comeback_type,
            },
            "worst_throw_game": {
                "match_id": worst.match_id,
                "throw": worst.biggest_throw,
                "early_dominance": worst.early_dominance_score,
                "comeback_type": worst.comeback_type,
            },
        },
    }


def _label(value, low, high, below, between, above):
    if value > high:
        return above
    if value < low:
        return below
    return between
