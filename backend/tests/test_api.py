"""The endpoints, against a real Postgres database and a fake Riot."""

import io
import json

from botocore.exceptions import ClientError
import pytest

import recap
import sample_data

SAMPLE = {"gameName": sample_data.GAME_NAME, "tagLine": sample_data.TAG_LINE}


def get(client, path, player=SAMPLE):
    response = client.get(path, query_string=player)
    return response.status_code, response.get_json()


def count(module, model, **filters):
    with module.app.app_context():
        return model.query.filter_by(**filters).count()


def test_stats_then_timelines(backend):
    module, client, fake = backend

    status, stats = get(client, "/get-stats")
    assert status == 200
    assert stats["profile"]["total_matches"] == 120
    assert stats["sync"] == {"complete": True, "new_matches": 120, "failed_matches": 0}

    status, processed = get(client, "/process-timelines")
    assert (status, processed["processed"], processed["failed"]) == (200, 120, 0)

    status, timeline = get(client, "/get-timeline-stats")
    assert status == 200
    assert timeline["total_matches"] == 120
    assert sum(timeline["comeback_pattern"].values()) == 120


def test_a_second_visit_fetches_nothing_it_already_has(backend):
    _, client, fake = backend
    get(client, "/get-stats")
    get(client, "/process-timelines")
    fake.requests.clear()

    assert get(client, "/get-stats")[1]["sync"]["new_matches"] == 0
    assert get(client, "/process-timelines")[1]["skipped"] == 120
    assert fake.requests["match"] == fake.requests["timeline"] == 0


def test_two_players_can_share_a_match(backend):
    # The match table used to be keyed by match alone, so the second player's
    # whole batch of 50 was rejected and the error swallowed.
    module, client, fake = backend
    fake.accounts["rival/demo"] = "other-7"
    get(client, "/get-stats")
    status, rival = get(client, "/get-stats", {"gameName": "Rival", "tagLine": "DEMO"})

    assert status == 200
    assert rival["profile"]["total_matches"] == 120
    assert count(module, module.Match) == 240


def test_a_match_that_failed_is_loaded_on_the_next_visit(backend):
    # It used to be skipped for good once any newer match was stored.
    _, client, fake = backend
    fake.failing["/matches/SAMPLE_0050"] = 503
    first = get(client, "/get-stats")[1]
    assert first["sync"] == {"complete": False, "new_matches": 119, "failed_matches": 1}

    fake.failing.clear()
    second = get(client, "/get-stats")[1]
    assert second["sync"] == {"complete": True, "new_matches": 1, "failed_matches": 0}
    assert second["profile"]["total_matches"] == 120


def test_stored_players_still_work_when_the_riot_key_expires(backend):
    _, client, fake = backend
    get(client, "/get-stats")
    get(client, "/process-timelines")
    fake.failing["/"] = 403

    # Riot IDs are not case sensitive.
    player = {"gameName": "sample PLAYER", "tagLine": "demo"}
    status, stats = get(client, "/get-stats", player)
    assert status == 200
    assert stats["profile"]["total_matches"] == 120
    assert stats["sync"]["complete"] is False
    assert get(client, "/get-timeline-stats", player)[0] == 200


@pytest.mark.parametrize("riot_status, expected", [(403, 502), (429, 429), (599, 502)])
def test_an_unknown_player_reports_why_riot_failed(backend, riot_status, expected):
    _, client, fake = backend
    fake.failing["/"] = riot_status
    status, body = get(client, "/get-stats")
    assert status == expected
    assert body["error"]


def test_a_riot_id_that_no_longer_exists_is_not_served_from_storage(backend):
    _, client, fake = backend
    get(client, "/get-stats")
    fake.accounts.clear()
    assert get(client, "/get-stats")[0] == 404


def test_failed_match_list_is_not_reported_as_no_games(backend):
    _, client, fake = backend
    fake.failing["/by-puuid/"] = 503
    assert get(client, "/get-stats")[0] == 502


def test_processing_stops_when_riot_refuses_everything(backend):
    _, client, fake = backend
    get(client, "/get-stats")
    fake.failing["/timeline"] = 403
    fake.requests.clear()
    body = get(client, "/process-timelines")[1]
    assert (body["processed"], body["failed"]) == (0, 120)
    assert fake.requests["match"] == 10  # one batch, not twelve


def test_a_malformed_timeline_does_not_stop_the_others(backend):
    # The old error path raised a NameError of its own and lost the batch.
    _, client, fake = backend
    fake.timelines["SAMPLE_0003"] = {"info": {"participants": [{"oops": 1}], "frames": []}}
    get(client, "/get-stats")
    body = get(client, "/process-timelines")[1]
    assert (body["processed"], body["failed"]) == (119, 1)


def test_summaries_from_the_old_formula_are_analysed_again(backend):
    module, client, _ = backend
    get(client, "/get-stats")
    get(client, "/process-timelines")
    with module.app.app_context():
        module.MatchTimelineSummary.query.update(
            {"analysis_version": 1, "consistency_score": 0.0}
        )
        module.db.session.commit()

    assert get(client, "/process-timelines")[1]["processed"] == 120
    timeline = get(client, "/get-timeline-stats")[1]
    assert timeline["average_insights"]["consistency_score"] > 40


@pytest.mark.parametrize("path", ["/get-stats", "/process-timelines", "/get-timeline-stats"])
@pytest.mark.parametrize("player", [{}, {"gameName": "x"}, {"gameName": " ", "tagLine": "y"}])
def test_missing_parameters_are_rejected(backend, path, player):
    assert get(backend[1], path, player)[0] == 400


def test_unexpected_errors_do_not_leak_details(backend, monkeypatch):
    module, client, _ = backend

    def explode(_):
        raise RuntimeError("postgresql://user:hunter2@db")

    monkeypatch.setattr(module.analytics, "summarise_matches", explode)
    response = client.get("/get-stats", query_string=SAMPLE)
    assert response.status_code == 500
    assert response.get_json() == {"error": "An unexpected error occurred."}


# Recap ----------------------------------------------------------------------

RECAP = {
    "personality_profile": "p", "strengths": ["a", "b", "c"], "weaknesses": ["d", "e", "f"],
    "playstyle_summary": "s", "actionable_tip": "t", "fun_highlight": "h",
}


class FakeBedrock:
    def __init__(self, body=None, error=None):
        self.body, self.error, self.calls = body, error, []

    def invoke_model(self, modelId, body):
        self.calls.append((modelId, json.loads(body)))
        if self.error:
            raise self.error
        return {"body": io.BytesIO(json.dumps(self.body).encode())}


def reply(text, stop_reason="end_turn"):
    return {"stop_reason": stop_reason, "content": [
        {"type": "thinking", "thinking": ""}, {"type": "text", "text": text},
    ]}


def test_recap_uses_the_stored_numbers(backend, monkeypatch):
    module, client, _ = backend
    get(client, "/get-stats")
    get(client, "/process-timelines")
    fake = FakeBedrock(reply(json.dumps(RECAP)))
    monkeypatch.setattr(module, "bedrock", fake)

    response = client.post("/generate-recap", json=SAMPLE)

    assert response.status_code == 200
    assert response.get_json()["recap"] == RECAP
    prompt = fake.calls[0][1]["messages"][0]["content"]
    assert '"total_matches": 120' in prompt
    assert "kill_positions" not in prompt


@pytest.mark.parametrize("fake", [
    FakeBedrock(reply("Sorry, no.")),
    FakeBedrock(reply("{}")),
    FakeBedrock(reply(json.dumps(RECAP), stop_reason="max_tokens")),
    FakeBedrock(reply("", stop_reason="refusal")),
    FakeBedrock(error=ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "InvokeModel")),
])
def test_a_bad_recap_is_an_error_not_a_half_filled_page(backend, monkeypatch, fake):
    module, client, _ = backend
    get(client, "/get-stats")
    monkeypatch.setattr(module, "bedrock", fake)
    response = client.post("/generate-recap", json=SAMPLE)
    assert response.status_code == 502
    assert list(response.get_json()) == ["error"]


@pytest.mark.parametrize("body", [None, [], {"gameName": 5, "tagLine": "x"}])
def test_recap_rejects_bad_bodies(backend, body):
    assert backend[1].post("/generate-recap", json=body).status_code == 400


def test_recap_schema_and_parser_agree():
    assert recap.SCHEMA["required"] == list(recap.FIELDS)
    assert recap.parse_response(reply(json.dumps(RECAP))) == RECAP


# Migration ------------------------------------------------------------------

def test_migration_keeps_existing_rows(backend):
    module, client, _ = backend
    from flask_migrate import downgrade, upgrade
    from pathlib import Path

    folder = str(Path(module.__file__).parent / "migrations")
    get(client, "/get-stats")
    get(client, "/process-timelines")
    with module.app.app_context():
        read = "SELECT md5(string_agg(m::text, '' ORDER BY id)) FROM match m"
        before = module.db.session.execute(module.db.text(read)).scalar()
        module.db.session.remove()
        downgrade(directory=folder, revision="853f56d15357")
        upgrade(directory=folder)
        assert module.db.session.execute(module.db.text(read)).scalar() == before
        assert {r.analysis_version for r in module.MatchTimelineSummary.query} == {1}
