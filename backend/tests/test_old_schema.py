"""The app has to keep working on a database that has not been updated yet."""

import json

from conftest import migrate_to
from test_api import RECAP, SAMPLE, FakeBedrock, count, get, reply

RIVAL = {"gameName": "Rival", "tagLine": "DEMO"}


def test_every_endpoint_works(old_backend, monkeypatch):
    module, client, _ = old_backend
    monkeypatch.setattr(module, "bedrock", FakeBedrock(reply(json.dumps(RECAP))))

    status, stats = get(client, "/get-stats")
    assert status == 200
    assert stats["profile"]["total_matches"] == 120
    assert stats["sync"] == {"complete": True, "new_matches": 120, "failed_matches": 0}
    assert get(client, "/process-timelines")[1]["processed"] == 120
    status, timeline = get(client, "/get-timeline-stats")
    assert (status, timeline["total_matches"]) == (200, 120)
    assert client.post("/generate-recap", json=SAMPLE).status_code == 200


def test_a_second_visit_fetches_nothing_new(old_backend):
    _, client, _ = old_backend
    get(client, "/get-stats")
    get(client, "/process-timelines")
    assert get(client, "/get-stats")[1]["sync"]["new_matches"] == 0
    assert get(client, "/process-timelines")[1]["skipped"] == 120


def test_a_shared_match_costs_only_itself(old_backend):
    module, client, fake = old_backend
    fake.accounts["rival/demo"] = "other-7"
    everything = fake.matches
    fake.matches = dict(list(everything.items())[:20])
    get(client, "/get-stats")

    fake.matches = everything
    status, rival = get(client, "/get-stats", RIVAL)
    assert status == 200
    assert rival["profile"]["total_matches"] == 100
    assert rival["sync"] == {"complete": False, "new_matches": 100, "failed_matches": 20}
    assert count(module, module.Match, puuid="other-7") == 100


def test_riot_being_down_is_reported(old_backend):
    _, client, fake = old_backend
    get(client, "/get-stats")
    fake.failing["/"] = 403
    assert get(client, "/get-stats")[0] == 502


def test_the_update_is_noticed_without_a_restart(old_backend):
    module, client, fake = old_backend
    fake.accounts["rival/demo"] = "other-7"
    get(client, "/get-stats")
    get(client, "/process-timelines")

    migrate_to(module, "head")

    assert get(client, "/get-stats", RIVAL)[1]["profile"]["total_matches"] == 120
    assert count(module, module.Match) == 240
    # Stored before the update, so the scores are worked out again.
    assert get(client, "/process-timelines")[1]["processed"] == 120
    assert count(module, module.Player) >= 1
