"""Write the sample player's results that the website ships with.

    cd backend && python scripts/build_demo.py

The games are made up (see sample_data.py) but the numbers are not: they come
from the same analytics code as a real player's. Run this again after changing
analytics.py or sample_data.py; a test fails if the file is out of date.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import analytics  # noqa: E402
import sample_data  # noqa: E402

OUTPUT = BACKEND.parent / "frontend/my-app/lib/demo-data.json"


def build():
    games = sample_data.games()
    puuid = sample_data.PUUID
    matches = [
        SimpleNamespace(**analytics.match_row(match_id, match, puuid))
        for match_id, match, _ in games
    ]
    timelines = [
        SimpleNamespace(
            match_id=match_id, **analytics.analyse_timeline(timeline, match, puuid)
        )
        for match_id, match, timeline in games
    ]
    stats = analytics.summarise_matches(matches)
    record = stats.pop("record")
    timeline = analytics.summarise_timelines(timelines)
    return {
        "stats": {
            "profile": {
                "gameName": sample_data.GAME_NAME,
                "tagLine": sample_data.TAG_LINE,
                "puuid": puuid,
                **record,
            },
            **stats,
        },
        "timeline": {"puuid": puuid, **timeline},
        "recap": {
            "recap": sample_recap(record, stats, timeline),
            "stats_summary": {
                "total_matches": record["total_matches"],
                "win_rate": record["win_rate"],
                "most_played_champion": stats["most_played_champion"],
            },
        },
    }


def sample_recap(record, stats, timeline):
    """A recap written by hand around the real numbers. No model is called."""
    impact = stats["impact_stats"]
    core = stats["core_averages"]
    insights = timeline["average_insights"]
    pattern = timeline["comeback_pattern"]
    return {
        "personality_profile": (
            f"You play for the early lead. Across {record['total_matches']} games you were "
            f"{insights['early_dominance']:.0f} gold ahead of the average enemy in the first "
            "ten minutes, and you spend that lead by moving around the map."
        ),
        "strengths": [
            f"{impact['kill_participation']:.0f}% kill participation: you are in most of your team's fights.",
            f"{pattern['dominant_wins']} wins where you led early and kept the lead.",
            f"A {record['win_rate']}% win rate over the year.",
        ],
        "weaknesses": [
            f"{pattern['throws']} losses after an early lead.",
            f"{core['deaths']:.1f} deaths a game.",
            f"{impact['vision_share']:.0f}% of your team's vision score, below an even fifth.",
        ],
        "playstyle_summary": (
            f"{stats['most_played_champion']} is your most played champion. Your roam score of "
            f"{insights['roam_score']:.1f} puts you in the heavy roamer group, and your gold "
            f"difference moves enough for a consistency score of {insights['consistency_score']:.0f}."
        ),
        "actionable_tip": (
            f"Look at the {pattern['throws']} games you lost from ahead before anything else. "
            "Place vision before you move, and take an objective with the lead instead of another fight."
        ),
        "fun_highlight": f"You came back to win {pattern['comeback_wins']} games you were losing early.",
    }


if __name__ == "__main__":
    OUTPUT.write_text(json.dumps(build(), separators=(",", ":")) + "\n")
    print(f"Wrote {OUTPUT} ({OUTPUT.stat().st_size // 1024} KB)")
