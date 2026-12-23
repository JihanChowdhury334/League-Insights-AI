"""A real Postgres database and a stand-in for Riot.

The endpoint tests write to the database named by TEST_DATABASE_URL and empty
its tables between tests. They are skipped when it is not set, and refuse to
run unless the name contains "test".
"""

import os
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
if TEST_DATABASE_URL:
    if "test" not in TEST_DATABASE_URL.rsplit("/", 1)[-1]:
        raise RuntimeError("TEST_DATABASE_URL must name a database containing 'test'")
    # Set before app.py loads .env, which never overrides existing variables.
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("RIOT_API_KEY", "RGAPI-00000000-0000-0000-0000-000000000000")

import riot  # noqa: E402
import sample_data  # noqa: E402


class FakeRiot:
    """Answers the Riot URLs the app calls from generated games."""

    def __init__(self, games):
        self.matches = {match_id: match for match_id, match, _ in games}
        self.timelines = {match_id: timeline for match_id, _, timeline in games}
        self.accounts = {"sample player/demo": sample_data.PUUID}
        self.failing = {}  # path fragment -> status
        self.requests = Counter()

    async def get(self, session, url, *, label="", **_):
        path = url.split(".api.riotgames.com", 1)[1]
        for fragment, status in self.failing.items():
            if fragment in path:
                return riot.RiotResponse(status)
        self.requests[label or "account"] += 1

        if "/by-riot-id/" in path:
            riot_id = path.split("/by-riot-id/")[1].replace("%20", " ").lower()
            puuid = self.accounts.get(riot_id)
            return riot.RiotResponse(200, {"puuid": puuid}) if puuid else riot.RiotResponse(404)
        if "/by-puuid/" in path:
            puuid = path.split("/by-puuid/")[1].split("/")[0]
            start = int(re.search(r"start=(\d+)", path)[1]) if "start=" in path else 0
            count = int(re.search(r"count=(\d+)", path)[1])
            ids = [
                i for i, m in reversed(self.matches.items())
                if any(p["puuid"] == puuid for p in m["info"]["participants"])
            ]
            return riot.RiotResponse(200, ids[start:start + count])
        match_id = path.split("/matches/")[1].split("/")[0]
        source = self.timelines if path.endswith("/timeline") else self.matches
        return riot.RiotResponse(200, source[match_id])


@pytest.fixture(scope="session")
def sample_games():
    return sample_data.games(count=120)


@pytest.fixture(scope="session")
def migrated_app():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is not set")
    import app as module
    from flask_migrate import upgrade

    with module.app.app_context():
        upgrade(directory=str(Path(module.__file__).parent / "migrations"))
    return module


def migrate_to(module, revision):
    """Move the test database to a revision, forwards or back."""
    from flask_migrate import downgrade, upgrade

    folder = str(Path(module.__file__).parent / "migrations")
    with module.app.app_context():
        module.db.session.remove()
        (upgrade if revision == "head" else downgrade)(directory=folder, revision=revision)
    if revision != "head":
        module._schema_updated = False


@pytest.fixture
def old_backend(backend):
    """``backend`` on a database that has not had the December 2026 update."""
    module, _, _ = backend
    migrate_to(module, "853f56d15357")
    yield backend
    migrate_to(module, "head")


@pytest.fixture
def backend(migrated_app, sample_games, monkeypatch):
    """``(app module, test client, fake Riot)`` with an empty database."""
    fake = FakeRiot(sample_games)
    monkeypatch.setattr(riot, "riot_get", fake.get)

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(migrated_app.asyncio, "sleep", no_wait)
    riot.clear_cluster_cache()
    with migrated_app.app.app_context():
        for table in reversed(migrated_app.db.metadata.sorted_tables):
            migrated_app.db.session.execute(table.delete())
        migrated_app.db.session.commit()
        migrated_app.db.session.remove()
    return migrated_app, migrated_app.app.test_client(), fake
