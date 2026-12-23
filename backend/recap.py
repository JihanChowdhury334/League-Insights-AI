"""The AI season recap: what is sent to Claude and how the answer is read."""

import json

FIELDS = (
    "personality_profile",
    "strengths",
    "weaknesses",
    "playstyle_summary",
    "actionable_tip",
    "fun_highlight",
)
LIST_FIELDS = ("strengths", "weaknesses")

SCHEMA = {
    "type": "object",
    "properties": {
        name: (
            {"type": "array", "items": {"type": "string"}}
            if name in LIST_FIELDS
            else {"type": "string"}
        )
        for name in FIELDS
    },
    "required": list(FIELDS),
    "additionalProperties": False,
}

PROMPT = """You are Rift Rewind AI.

Write a season recap directly to the player, in second person ("you").

Rules:
- Use only information found in STATS_DATA and TIMELINE_DATA. Do not invent
  champions, events or map positions.
- Give exactly three strengths and three weaknesses. Keep each one short and
  tie it to a number in the data.
- Base fun_highlight on a theme such as a comeback, a gold spike or a throw.

STATS_DATA:
{stats}

TIMELINE_DATA:
{timeline}
"""


class RecapError(Exception):
    """The model did not return a usable recap."""


def request_body(player, stats, timeline):
    """The Bedrock ``InvokeModel`` body for one player's recap.

    ``stats`` comes from ``analytics.summarise_matches`` and ``timeline`` from
    ``analytics.summarise_timelines`` (or is ``None``). Kill positions are left
    out: there can be thousands and they mean nothing without the map.
    """
    stats_data = {
        "profile": {**player, **stats["record"]},
        "core_averages": stats["core_averages"],
        "impact_stats": stats["impact_stats"],
        "most_played_champion": stats["most_played_champion"],
        "role_distribution": stats["role_distribution"],
    }
    if timeline is None:
        timeline_data = {"note": "No timeline data available"}
    else:
        timeline_data = {
            "total_matches": timeline["total_matches"],
            "average_insights": timeline["average_insights"],
            "playstyle_identity": timeline["playstyle_identity"],
            "comeback_pattern": timeline["comeback_pattern"],
            "objectives": timeline["heatmap"]["objectives"],
        }
    prompt = PROMPT.format(
        stats=json.dumps(stats_data, indent=2),
        timeline=json.dumps(timeline_data, indent=2),
    )
    return {
        "anthropic_version": "bedrock-2023-05-31",
        # Covers the model's thinking as well as the recap itself.
        "max_tokens": 8000,
        "output_config": {
            "effort": "low",
            "format": {"type": "json_schema", "schema": SCHEMA},
        },
        "messages": [{"role": "user", "content": prompt}],
    }


def parse_response(body):
    """Return the recap from a Bedrock response body, or raise ``RecapError``."""
    if body.get("stop_reason") != "end_turn":
        raise RecapError(f"model stopped early: {body.get('stop_reason')}")

    # Thinking blocks can come before the text, so do not assume position 0.
    text = next(
        (b.get("text", "") for b in reversed(body.get("content", []))
         if b.get("type") == "text"),
        "",
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise RecapError("model did not return JSON") from None

    if not isinstance(data, dict):
        raise RecapError("model did not return an object")
    for name in FIELDS:
        value = data.get(name)
        expected = list if name in LIST_FIELDS else str
        if not value or not isinstance(value, expected):
            raise RecapError(f"recap is missing {name}")
    return {name: data[name] for name in FIELDS}
