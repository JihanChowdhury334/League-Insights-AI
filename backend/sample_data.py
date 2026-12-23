"""A made-up player with a year of made-up games.

The payloads have the shape of Riot's Match-V5 responses, so they run through
the same code as real games. Used by the tests and by
``scripts/build_demo.py``, which produces the demo the website ships with.
Nothing here describes a real person or a real match.
"""

import random
from datetime import datetime, timedelta, timezone

GAME_NAME = "Sample Player"
TAG_LINE = "DEMO"
PUUID = "sample-player"

# Blue side starts bottom left (0, 0); red side top right (about 15000, 15000).
LANES = {
    "TOP": (2200, 12600),
    "JUNGLE": (6600, 8600),
    "MIDDLE": (7400, 7500),
    "BOTTOM": (12600, 2200),
    "UTILITY": (12000, 2600),
}
ROLES = list(LANES)
MY_ROLES = {"JUNGLE": 58, "MIDDLE": 27, "TOP": 9, "UTILITY": 6}
MY_CHAMPIONS = {
    "JUNGLE": ["LeeSin", "LeeSin", "Viego", "JarvanIV", "Vi"],
    "MIDDLE": ["Ahri", "Ahri", "Syndra", "Orianna"],
    "TOP": ["Aatrox", "Camille"],
    "UTILITY": ["Thresh", "Nautilus"],
    "": ["Ahri", "Ziggs", "Lux"],
}
OTHERS = ["Garen", "Jinx", "Leona", "Zed", "Sejuani", "Kaisa", "Lulu", "Ornn", "Sylas"]
# Gold per minute and lane minions per minute, by position.
GOLD = {"TOP": 380, "JUNGLE": 370, "MIDDLE": 400, "BOTTOM": 420, "UTILITY": 270}
MINIONS = {"TOP": 6.8, "JUNGLE": 0.9, "MIDDLE": 7.2, "BOTTOM": 7.6, "UTILITY": 1.0}


def games(count=160, end=datetime(2026, 11, 30, tzinfo=timezone.utc), seed=2027):
    """Return ``[(match_id, match, timeline)]``, oldest first."""
    rng = random.Random(seed)
    starts = sorted(end - timedelta(minutes=rng.randrange(360 * 24 * 60)) for _ in range(count))
    return [_game(rng, f"SAMPLE_{i:04d}", start) for i, start in enumerate(starts, 1)]


def _game(rng, match_id, start):
    aram = rng.random() < 0.08
    minutes = rng.randint(16, 24) if aram else rng.randint(19, 40)
    my_role = rng.choices(list(MY_ROLES), MY_ROLES.values())[0]
    my_index = ROLES.index(my_role)

    # One number per game for how it went: early lead, then a drift after it.
    early = rng.gauss(0.15, 1)
    drift = rng.gauss(0.1, 1)
    won = early * 0.5 + drift + rng.gauss(0, 0.5) > 0

    frames = _frames(rng, minutes, my_index, early, drift)
    kills = _kills(rng, minutes, my_index, won)
    objectives = _objective_events(rng, minutes, my_index, won)
    for minute, event in kills + objectives:
        frames[minute]["events"].append(event)

    participants = [
        _participant(rng, pid, frames, kills, won, minutes, aram, my_index)
        for pid in range(1, 11)
    ]
    match = {
        "metadata": {"matchId": match_id},
        "info": {
            "gameMode": "ARAM" if aram else "CLASSIC",
            "gameDuration": minutes * 60 + rng.randrange(60),
            "gameStartTimestamp": int(start.timestamp() * 1000),
            "participants": participants,
            "teams": [_team(team, won, objectives) for team in (100, 200)],
        },
    }
    timeline = {
        "info": {
            "participants": [
                {"participantId": p["participantId"], "puuid": p["puuid"]}
                for p in participants
            ],
            "frames": frames,
        }
    }
    return match_id, match, timeline


def _puuid(pid, my_index):
    return PUUID if pid == my_index + 1 else f"other-{pid}"


def _frames(rng, minutes, my_index, early, drift):
    gold = [500.0] * 10
    frames = []
    for minute in range(minutes + 1):
        participant_frames = {}
        for i in range(10):
            role = ROLES[i % 5]
            if minute:
                rate = GOLD[role] + rng.gauss(0, 70)
                if i == my_index:
                    rate += early * 45 if minute <= 10 else drift * 55
                    if rng.random() < 0.12:
                        rate += rng.choice([-250, 450, 600])
                gold[i] += max(120, rate)
            home = LANES[role] if i < 5 else tuple(reversed(LANES[role]))
            roams = role in ("JUNGLE", "UTILITY") or minute > 14
            spread = 2600 if roams else 900
            participant_frames[str(i + 1)] = {
                "participantId": i + 1,
                "totalGold": int(gold[i]),
                "level": min(18, 1 + int(minute * 0.72)),
                "position": _near(rng, home, spread),
            }
        frames.append(
            {
                "timestamp": minute * 60_000,
                "participantFrames": participant_frames,
                "events": [],
            }
        )
    return frames


def _near(rng, point, spread):
    return {
        axis: int(min(14600, max(300, rng.gauss(value, spread))))
        for axis, value in zip("xy", point)
    }


def _kills(rng, minutes, my_index, won):
    events = []
    for team in (0, 5):
        ahead = won == (team == 0)
        for _ in range(int(minutes * rng.uniform(0.75, 1.15) * (1.15 if ahead else 0.75))):
            killer = team + rng.choices(range(5), [3, 4, 5, 5, 1])[0]
            if team == 0 and rng.random() < 0.08:
                killer = my_index
            victim = (5 - team) + rng.randrange(5)
            helpers = [
                team + i + 1 for i in range(5)
                if team + i != killer and rng.random() < 0.42
            ]
            minute = rng.randint(3, minutes)
            place = LANES[ROLES[killer % 5]] if minute < 14 else rng.choice(list(LANES.values()))
            events.append((minute, {
                "type": "CHAMPION_KILL",
                "timestamp": minute * 60_000 - rng.randrange(60_000),
                "killerId": killer + 1,
                "victimId": victim + 1,
                "assistingParticipantIds": helpers,
                "position": _near(rng, place, 1500),
            }))
    return events


def _objective_events(rng, minutes, my_index, won):
    def killer(ours):
        if ours and rng.random() < 0.35:
            return my_index + 1
        return rng.randint(1, 5) if ours else rng.randint(6, 10)

    events = []
    share = 0.66 if won else 0.34
    schedule = [("DRAGON", m) for m in range(6, minutes, 6)]
    schedule += [("BARON_NASHOR", m) for m in range(22, minutes, 8)]
    schedule += [("RIFTHERALD", 15)]
    for monster, minute in schedule:
        events.append((minute, {
            "type": "ELITE_MONSTER_KILL",
            "monsterType": monster,
            "killerId": killer(rng.random() < share),
        }))
    for ours, towers in ((True, rng.randint(6, 10) if won else rng.randint(0, 5)),
                         (False, rng.randint(0, 5) if won else rng.randint(6, 10))):
        for n in range(towers):
            events.append((rng.randint(10, minutes), {
                "type": "BUILDING_KILL",
                "buildingType": "INHIBITOR_BUILDING" if n == 8 else "TOWER_BUILDING",
                "killerId": killer(ours),
            }))
    return events


def _participant(rng, pid, frames, kills, won, minutes, aram, my_index):
    index = pid - 1
    role = ROLES[index % 5]
    blue = index < 5
    champion_key = "" if aram else role
    mine = [e for _, e in kills]
    taken = sum(e["killerId"] == pid for e in mine)
    damage_rate = {"TOP": 620, "JUNGLE": 520, "MIDDLE": 800, "BOTTOM": 830, "UTILITY": 280}[role]
    camps = 4.6 if role == "JUNGLE" else 0.3
    return {
        "participantId": pid,
        "puuid": _puuid(pid, my_index),
        "teamId": 100 if blue else 200,
        "win": won if blue else not won,
        "teamPosition": champion_key,
        "championName": rng.choice(MY_CHAMPIONS[champion_key] if index == my_index else OTHERS),
        "kills": taken,
        "deaths": sum(e["victimId"] == pid for e in mine),
        "assists": sum(pid in e["assistingParticipantIds"] for e in mine),
        "totalDamageDealtToChampions": int(minutes * damage_rate * rng.uniform(0.7, 1.35)),
        "totalDamageTaken": int(minutes * rng.uniform(550, 1050)),
        "totalTimeSpentDead": rng.randint(30, 300),
        "goldEarned": frames[-1]["participantFrames"][str(pid)]["totalGold"],
        "totalMinionsKilled": 0 if aram else int(minutes * MINIONS[role] * rng.uniform(0.8, 1.15)),
        "neutralMinionsKilled": 0 if aram else int(minutes * camps * rng.uniform(0.8, 1.15)),
        "totalEnemyJungleMinionsKilled": rng.randint(0, 14),
        "totalAllyJungleMinionsKilled": rng.randint(20, 110) if role == "JUNGLE" else rng.randint(0, 8),
        "visionScore": int(minutes * (2.1 if role == "UTILITY" else 0.85) * rng.uniform(0.7, 1.3)),
        "wardsPlaced": rng.randint(4, 30),
        "wardsKilled": rng.randint(0, 9),
    }


def _team(team, won, objectives):
    ours = range(1, 6) if team == 100 else range(6, 11)

    def taken(field, name):
        return {
            "kills": sum(
                e.get(field) == name and e["killerId"] in ours for _, e in objectives
            )
        }

    return {
        "teamId": team,
        "win": won == (team == 100),
        "objectives": {
            "dragon": taken("monsterType", "DRAGON"),
            "baron": taken("monsterType", "BARON_NASHOR"),
            "riftHerald": taken("monsterType", "RIFTHERALD"),
            "tower": taken("buildingType", "TOWER_BUILDING"),
            "inhibitor": taken("buildingType", "INHIBITOR_BUILDING"),
        },
    }
