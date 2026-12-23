"""The API description and the shipped demo have to match what the code does."""

import json
from pathlib import Path

import jsonschema
import pytest

from scripts import build_demo

BACKEND = Path(__file__).resolve().parent.parent
SPEC = json.loads((BACKEND / "openapi.json").read_text())


@pytest.fixture
def checked(backend, monkeypatch):
    """Call an endpoint and check the answer against openapi.json."""
    from test_api import RECAP, SAMPLE, FakeBedrock, reply

    module, client, fake = backend
    monkeypatch.setattr(module, "bedrock", FakeBedrock(reply(json.dumps(RECAP))))

    def call(path, expected, method="get", **player):
        player = player or SAMPLE
        arguments = {"json": player} if method == "post" else {"query_string": player}
        response = getattr(client, method)(path, **arguments)
        assert response.status_code == expected
        described = SPEC["paths"][path][method]["responses"][str(expected)]
        if "$ref" in described:
            described = SPEC["components"]["responses"][described["$ref"].split("/")[-1]]
        schema = described["content"]["application/json"]["schema"]
        jsonschema.Draft202012Validator(
            {**schema, "components": SPEC["components"]}
        ).validate(response.get_json())

    return call


def test_every_answer_matches_the_description(checked):
    checked("/health", 200)
    checked("/get-timeline-stats", 404)
    checked("/get-stats", 200)
    checked("/process-timelines", 200)
    checked("/get-timeline-stats", 200)
    checked("/generate-recap", 200, method="post")


def test_errors_match_the_description(checked):
    checked("/get-stats", 404, gameName="Nobody", tagLine="X")
    checked("/get-stats", 400, gameName="Nobody")
    checked("/process-timelines", 404, gameName="Nobody", tagLine="X")
    checked("/generate-recap", 400, method="post", gameName="Nobody")


def test_every_route_is_described(migrated_app):
    routes = {r.rule for r in migrated_app.app.url_map.iter_rules() if r.endpoint != "static"}
    assert routes - {"/"} == set(SPEC["paths"])


def test_the_shipped_demo_is_up_to_date():
    shipped = json.loads(build_demo.OUTPUT.read_text())
    assert shipped == json.loads(json.dumps(build_demo.build())), (
        "Run: python scripts/build_demo.py"
    )
