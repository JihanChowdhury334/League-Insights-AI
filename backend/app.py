import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError

import analytics
import recap
import riot

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
log = logging.getLogger("rift_rewind")

# Load .env relative to this file so the working directory does not matter.
# riot.py loads it too, so the key is populated before it is imported.
load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")

# Initialize Flask app
app = Flask(__name__)
CORS(app)

# Riot API credentials and routing live in riot.py. The key is read from the
# environment only -- never hardcoded -- so it can be rotated without a deploy.

# AWS Bedrock model. AWS retired the original choice, Claude 3 Haiku, on
# 10 September 2026. The "us." prefix is the inference profile that Haiku 5.5
# needs from US and Canadian regions.
BEDROCK_MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "us.anthropic.claude-haiku-5-5")

# Safety bound on Match-V5 ID pagination (100 IDs per page).
MAX_MATCH_PAGES = int(os.getenv("MAX_MATCH_PAGES", "50"))

try:
    riot.validate_api_key()
    log.info("Riot API key loaded: %s", riot.masked_api_key())
except riot.RiotConfigError as exc:
    # Warn loudly but keep booting: /health reports the bad config, and the
    # non-Riot endpoints still work. A hard exit here would make a missing env
    # var look like a crashed deploy.
    log.error("Riot configuration: %s", exc)

# Add database configuration
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv("DATABASE_URL")
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Update database configuration to include connection health checks
# FIX SSL TIMEOUT / STALE CONNECTION ERRORS
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    "pool_pre_ping": True,     # Always verify connection
    "pool_recycle": 280,       # Recycle before DB closes idle SSL (~300 sec)
    "pool_size": 5,
    "max_overflow": 10
}

# Initialize SQLAlchemy and Flask-Migrate
db = SQLAlchemy(app)
migrate = Migrate(app, db)

# Initialize AWS Bedrock client
try:
    bedrock = boto3.client(
        "bedrock-runtime",
        region_name=os.getenv("AWS_REGION", "us-east-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
        # Bedrock can take 90 seconds to compile a JSON schema it has not seen.
        config=Config(read_timeout=120),
    )
except Exception:
    log.exception("Could not create the AWS Bedrock client")
    bedrock = None

class Match(db.Model):
    """One player's side of one match.

    The key covers both columns because two players looked up in the app can
    have played in the same match.
    """
    id = db.Column(db.String, primary_key=True)
    puuid = db.Column(db.String, primary_key=True, index=True)
    game_mode = db.Column(db.String, nullable=False)
    duration = db.Column(db.Integer, nullable=False)
    win = db.Column(db.Boolean, nullable=False)
    timestamp = db.Column(db.BigInteger, nullable=False, index=True)

    # Identity
    role = db.Column(db.String, nullable=False)
    champion = db.Column(db.String, nullable=False)

    # Core Combat Stats
    kills = db.Column(db.Integer, nullable=False)
    deaths = db.Column(db.Integer, nullable=False)
    assists = db.Column(db.Integer, nullable=False)
    damage = db.Column(db.Integer, nullable=False)  # totalDamageDealtToChampions
    damage_taken = db.Column(db.Integer, nullable=False)  # totalDamageTaken
    time_dead = db.Column(db.Integer, nullable=False)  # totalTimeSpentDead

    # Economy
    gold = db.Column(db.Integer, nullable=False)  # goldEarned

    # Farming
    cs = db.Column(db.Integer, nullable=False)  # totalMinionsKilled
    neutral_cs = db.Column(db.Integer, nullable=False)  # neutralMinionsKilled
    enemy_jungle_cs = db.Column(db.Integer, nullable=False)  # totalEnemyJungleMinionsKilled
    ally_jungle_cs = db.Column(db.Integer, nullable=False)  # totalAllyJungleMinionsKilled

    # Vision
    vision = db.Column(db.Integer, nullable=False)  # visionScore
    wards_placed = db.Column(db.Integer, nullable=False)
    wards_killed = db.Column(db.Integer, nullable=False)

    # Objectives
    dragons = db.Column(db.Integer, nullable=False)
    barons = db.Column(db.Integer, nullable=False)
    heralds = db.Column(db.Integer, nullable=False)
    towers = db.Column(db.Integer, nullable=False)
    inhibitors = db.Column(db.Integer, nullable=False)

    # Team Totals (computed)
    team_kills = db.Column(db.Integer, nullable=False)
    team_damage = db.Column(db.Integer, nullable=False)
    team_gold = db.Column(db.Integer, nullable=False)
    team_vision = db.Column(db.Integer, nullable=False)

class MatchTimelineSummary(db.Model):
    __tablename__ = "match_timeline_summary"

    match_id = db.Column(db.String, primary_key=True)
    puuid = db.Column(db.String, primary_key=True)

    early_dominance_score = db.Column(db.Float)
    midgame_swing_score = db.Column(db.Float)
    consistency_score = db.Column(db.Float)

    level_6_timestamp = db.Column(db.Integer)
    level_11_timestamp = db.Column(db.Integer)
    level_16_timestamp = db.Column(db.Integer)

    biggest_spike = db.Column(db.Float)
    biggest_throw = db.Column(db.Float)

    roam_score = db.Column(db.Float)

    kill_positions = db.Column(db.JSON)
    objective_presence = db.Column(db.JSON)

    comeback_type = db.Column(db.String)
    duration = db.Column(db.Integer)

    # Which version of analytics.analyse_timeline() wrote this row.
    analysis_version = db.Column(db.Integer, nullable=False, server_default="1")


class Player(db.Model):
    """The last known account behind a Riot ID.

    Lets the app show what it already stored when Riot cannot be reached or
    the API key has expired.
    """
    riot_id = db.Column(db.String, primary_key=True)  # lower case, "name#tag"
    puuid = db.Column(db.String, nullable=False)


_schema_updated = False


def schema_updated():
    """Whether migration a41c7e90b2d6 has been run on this database.

    The app keeps working without it, with less: a match is kept for only one
    of the searched players who shared it, players cannot be looked up while
    Riot is down, and old timeline scores are not recalculated. The app never
    runs the migration itself. It notices when it has been run, so no restart
    is needed.
    """
    global _schema_updated
    if not _schema_updated:
        # The migration is one transaction, so its table stands for all of it.
        _schema_updated = db.session.scalar(
            db.select(db.func.to_regclass("player").isnot(None))
        )
        if not _schema_updated:
            log.warning("The database needs an update: back it up, then run 'flask db upgrade'")
    return _schema_updated


# Root endpoint
@app.route("/")
def home():
    """Returns a status message indicating the backend is online."""
    return jsonify({"status": "Rift Rewind Backend Online"})


@app.route("/health")
def health():
    """Report which dependencies are actually configured.

    Deploys used to fail opaquely -- a missing key or database URL only showed
    up as a 500 from a data endpoint. This makes misconfiguration greppable
    from a single request, without ever echoing the secrets themselves.
    """
    try:
        riot.validate_api_key()
        riot_status = "ok"
    except riot.RiotConfigError as exc:
        riot_status = f"error: {exc}"

    try:
        db.session.execute(db.text("SELECT 1"))
        db_status = "ok"
    except Exception as exc:
        db_status = f"error: {type(exc).__name__}"

    checks = {
        "riot_api_key": riot_status,
        "riot_api_key_fingerprint": riot.masked_api_key(),
        "database": db_status,
        "bedrock": "ok" if bedrock else "not configured",
    }
    healthy = riot_status == "ok" and db_status == "ok"
    return jsonify({"status": "healthy" if healthy else "degraded", "checks": checks}), (
        200 if healthy else 503
    )


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class ApiError(Exception):
    """A failure with a message that is safe to show to the caller."""

    def __init__(self, message, status):
        super().__init__(message)
        self.message = message
        self.status = status


@app.errorhandler(ApiError)
def handle_api_error(error):
    return jsonify({"error": error.message}), error.status


@app.errorhandler(500)
def handle_unexpected_error(error):
    # Flask has already logged the traceback. The caller only learns that it
    # failed: exception text can carry connection strings and URLs.
    return jsonify({"error": "An unexpected error occurred."}), 500


# Riot status -> (client-facing message, status we return to the browser).
# riot.py uses 599 internally for "never got a response"; that is not a real
# HTTP status, so it is translated to 502 before it reaches a client. A bad
# key is our fault rather than the caller's, so it is reported as a 5xx.
ACCOUNT_ERRORS = {
    401: ("Riot API key is missing or malformed.", 500),
    403: ("Riot API key is invalid or expired.", 502),
    404: ("Riot ID not found. Check the name and tag.", 404),
    429: ("Rate limited by the Riot API. Try again shortly.", 429),
    599: ("Could not reach the Riot API.", 502),
}


def account_failure(status):
    """Turn an Account-V1 failure into a specific ``ApiError``."""
    message, http_status = ACCOUNT_ERRORS.get(
        status, (f"Failed to fetch account data (HTTP {status}).", 502)
    )
    return ApiError(message, http_status)


# --------------------------------------------------------------------------
# Players
# --------------------------------------------------------------------------

def riot_id_from(source):
    game_name = source.get("gameName")
    tag_line = source.get("tagLine")
    if not (isinstance(game_name, str) and isinstance(tag_line, str)
            and game_name.strip() and tag_line.strip()):
        raise ApiError("Missing required parameters: gameName and tagLine.", 400)
    return game_name.strip(), tag_line.strip()


def stored_puuid(game_name, tag_line):
    if not schema_updated():
        return None
    player = db.session.get(Player, f"{game_name}#{tag_line}".lower())
    return player.puuid if player else None


async def lookup_puuid(session, game_name, tag_line):
    """Ask Riot who a Riot ID belongs to.

    Returns ``(puuid, live)``. ``live`` is false when Riot could not answer and
    the player was found among the ones already stored.
    """
    account = await riot.fetch_account(session, game_name, tag_line)
    puuid = (account.data or {}).get("puuid") if account.ok else None
    if puuid:
        if schema_updated():
            upsert(Player, [{"riot_id": f"{game_name}#{tag_line}".lower(), "puuid": puuid}])
        # Hand the connection back; what follows can take minutes.
        db.session.remove()
        return puuid, True

    # A 404 is an answer: nobody has this Riot ID any more.
    if account.status != 404:
        puuid = stored_puuid(game_name, tag_line)
        if puuid:
            log.warning("Riot account lookup failed (%s); using stored data", account.status)
            return puuid, False
    raise account_failure(account.status)


async def known_puuid(game_name, tag_line):
    """The player's id for endpoints that only read stored data."""
    puuid = stored_puuid(game_name, tag_line)
    if puuid:
        return puuid
    async with riot.new_session() as session:
        puuid, _ = await lookup_puuid(session, game_name, tag_line)
    return puuid


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def upsert(model, rows, batch_size=50, attempts=3):
    """Insert rows, replacing any that share a primary key. Returns how many.

    Each batch commits on its own, so one failure keeps the work before it.
    Dropped connections are retried: the database closes idle ones while a
    long Riot fetch is running.
    """
    # Before the update, a match belongs to the first player it was stored for.
    # Leave it with them, and keep the rest of the batch.
    skip_taken = model is Match and not schema_updated()
    db.session.remove()
    written = 0
    keys = [column.name for column in model.__table__.primary_key]
    for start in range(0, len(rows), batch_size):
        batch = rows[start:start + batch_size]
        statement = insert(model).values(batch)
        if skip_taken:
            statement = statement.on_conflict_do_nothing()
        else:
            statement = statement.on_conflict_do_update(
                index_elements=keys,
                set_={name: statement.excluded[name] for name in batch[0] if name not in keys},
            )
        for attempt in range(1, attempts + 1):
            try:
                count = db.session.execute(statement).rowcount
                db.session.commit()
                written += count
                break
            except OperationalError:
                db.session.rollback()
                if attempt == attempts:
                    raise
                log.warning("Database write failed; attempt %d of %d", attempt, attempts)
    return written


async def in_batches(items, size, pause, work):
    """Run ``work`` on every item, ``size`` at a time, and drop empty results.

    ``pause`` seconds between batches keep a normal run under Riot's short
    rate limit. riot.riot_get() waits out the long one when it is hit.

    Stops at the first batch where everything failed. With an expired key the
    alternative is minutes of requests that will all be refused.
    """
    results = []
    for start in range(0, len(items), size):
        if start:
            await asyncio.sleep(pause)
        batch = items[start:start + size]
        done = [r for r in await asyncio.gather(*map(work, batch)) if r]
        if not done:
            log.warning("A whole batch failed; stopping after %d of %d", start, len(items))
            break
        results += done
        log.info("Processed %d of %d", min(start + size, len(items)), len(items))
    return results


# --------------------------------------------------------------------------
# Riot fetches
# --------------------------------------------------------------------------

def match_api(cluster, path):
    return f"https://{cluster}.api.riotgames.com/lol/match/v5/matches/{path}"


async def fetch_match_ids(session, cluster, puuid):
    """Every match id from the last year. Returns ``(ids, complete)``."""
    since = int((datetime.now(timezone.utc) - timedelta(days=365)).timestamp())
    ids = []
    for page in range(MAX_MATCH_PAGES):
        url = match_api(
            cluster,
            f"by-puuid/{puuid}/ids?startTime={since}&start={page * 100}&count=100",
        )
        response = await riot.riot_get(session, url, label="match-ids")
        if not response.ok:
            log.warning("Match list page %d failed: HTTP %s", page, response.status)
            return ids, False
        batch = response.data or []
        ids += batch
        if len(batch) < 100:
            return ids, True
    log.warning("Stopped at the %d-page cap", MAX_MATCH_PAGES)
    return ids, False


async def sync_matches(session, puuid, tag_line, region):
    """Store the player's matches from the last year that are not stored yet.

    Compares the whole year against the database instead of starting from the
    newest stored match, so a match that failed to load once is picked up on
    the next visit.
    """
    cluster = await riot.resolve_cluster(
        session, puuid, tag_line=tag_line, requested_region=region
    )
    ids, complete = await fetch_match_ids(session, cluster, puuid)
    stored = set(db.session.scalars(db.select(Match.id).filter_by(puuid=puuid)))
    # Hand the connection back; fetching can take minutes.
    db.session.remove()
    missing = [match_id for match_id in ids if match_id not in stored]

    async def fetch(match_id):
        response = await riot.riot_get(session, match_api(cluster, match_id), label="match")
        if not response.ok:
            log.warning("Match %s failed: HTTP %s", match_id, response.status)
            return None
        return analytics.match_row(match_id, response.data or {}, puuid)

    rows = await in_batches(missing, 15, 1.3, fetch)
    written = upsert(Match, rows)
    return {
        "complete": complete and written == len(missing),
        "new_matches": written,
        "failed_matches": len(missing) - written,
    }


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------

@app.route("/get-stats", methods=["GET"])
async def get_stats():
    """Load the player's last year of matches, then summarise what is stored."""
    game_name, tag_line = riot_id_from(request.args)
    async with riot.new_session() as session:
        puuid, live = await lookup_puuid(session, game_name, tag_line)
        if live:
            sync = await sync_matches(session, puuid, tag_line, request.args.get("region"))
        else:
            sync = {"complete": False, "new_matches": 0, "failed_matches": 0}

    matches = Match.query.filter_by(puuid=puuid).order_by(Match.timestamp).all()
    if not matches:
        if not sync["complete"]:
            raise ApiError("Could not load this player's matches from Riot. Try again shortly.", 502)
        raise ApiError("No matches found for this player in the last year.", 404)

    summary = analytics.summarise_matches(matches)
    record = summary.pop("record")
    return jsonify({
        "profile": {
            "gameName": game_name, "tagLine": tag_line, "puuid": puuid, **record,
        },
        **summary,
        "sync": sync,
    })


@app.route("/process-timelines", methods=["GET"])
async def process_timelines():
    """Analyse the timeline of every stored match that still needs it."""
    game_name, tag_line = riot_id_from(request.args)
    puuid = await known_puuid(game_name, tag_line)

    match_ids = list(db.session.scalars(
        db.select(Match.id).filter_by(puuid=puuid).order_by(Match.timestamp.desc())
    ))
    if not match_ids:
        raise ApiError("No matches found in database. Run /get-stats first.", 404)
    analysed = db.select(MatchTimelineSummary.match_id).filter_by(puuid=puuid)
    if schema_updated():
        analysed = analysed.filter_by(analysis_version=analytics.ANALYSIS_VERSION)
    current = set(db.session.scalars(analysed))
    db.session.remove()
    todo = [match_id for match_id in match_ids if match_id not in current]

    rows = []
    if todo:
        async with riot.new_session() as session:
            cluster = await riot.resolve_cluster(
                session, puuid, tag_line=tag_line,
                requested_region=request.args.get("region"),
            )

            async def analyse(match_id):
                timeline, match = await asyncio.gather(
                    riot.riot_get(session, match_api(cluster, f"{match_id}/timeline"),
                                  label="timeline"),
                    riot.riot_get(session, match_api(cluster, match_id), label="match"),
                )
                if not (timeline.ok and match.ok):
                    log.warning("Timeline %s failed: HTTP %s, match HTTP %s",
                                match_id, timeline.status, match.status)
                    return None
                try:
                    summary = analytics.analyse_timeline(
                        timeline.data or {}, match.data or {}, puuid
                    )
                except (KeyError, TypeError, ValueError, AttributeError):
                    # One odd game should not cost the player the other 800.
                    log.exception("Could not analyse timeline %s", match_id)
                    return None
                return summary and {"match_id": match_id, **summary}

            rows = await in_batches(todo, 10, 1.5, analyse)
        if not schema_updated():
            rows = [{k: v for k, v in row.items() if k != "analysis_version"} for row in rows]
        upsert(MatchTimelineSummary, rows)

    return jsonify({
        "processed": len(rows),
        "skipped": len(match_ids) - len(todo),
        "failed": len(todo) - len(rows),
        "gameName": game_name,
        "tagLine": tag_line,
        "puuid": puuid,
        "message": "Timeline insights processed.",
    })


def timeline_rows(puuid):
    """Stored summaries, using only current ones once there are any.

    Older rows were scored differently, so averaging the two together would
    mean nothing.
    """
    query = MatchTimelineSummary.query.filter_by(puuid=puuid)
    if not schema_updated():
        return query.options(db.defer(MatchTimelineSummary.analysis_version)).all()
    rows = query.all()
    current = [r for r in rows if r.analysis_version == analytics.ANALYSIS_VERSION]
    return current or rows


@app.route("/get-timeline-stats", methods=["GET"])
async def get_timeline_stats():
    """Summarise the player's stored timelines."""
    puuid = await known_puuid(*riot_id_from(request.args))
    rows = timeline_rows(puuid)
    if not rows:
        raise ApiError("No timeline data found. Run /process-timelines first.", 404)
    return jsonify({"puuid": puuid, **analytics.summarise_timelines(rows)})


@app.route("/generate-recap", methods=["POST"])
async def generate_recap():
    """Write a season recap from the stored stats with Claude on AWS Bedrock."""
    data = request.get_json(silent=True)
    game_name, tag_line = riot_id_from(data if isinstance(data, dict) else {})
    if not bedrock:
        raise ApiError("AWS Bedrock is not configured.", 503)

    puuid = await known_puuid(game_name, tag_line)
    matches = Match.query.filter_by(puuid=puuid).order_by(Match.timestamp).all()
    if not matches:
        raise ApiError("No matches found. Run /get-stats first.", 404)
    stats = analytics.summarise_matches(matches)
    rows = timeline_rows(puuid)
    timeline = analytics.summarise_timelines(rows) if rows else None
    db.session.remove()

    body = recap.request_body({"gameName": game_name, "tagLine": tag_line}, stats, timeline)
    try:
        response = bedrock.invoke_model(modelId=BEDROCK_MODEL_ID, body=json.dumps(body))
        result = recap.parse_response(json.loads(response["body"].read()))
    except (ClientError, BotoCoreError):
        log.exception("Bedrock request failed")
        raise ApiError("The recap service is unavailable. Try again later.", 502) from None
    except recap.RecapError as error:
        log.error("Unusable recap: %s", error)
        raise ApiError("The recap could not be written this time. Try again.", 502) from None

    return jsonify({
        "recap": result,
        "stats_summary": {
            "total_matches": stats["record"]["total_matches"],
            "win_rate": stats["record"]["win_rate"],
            "most_played_champion": stats["most_played_champion"],
        },
    })


if __name__ == "__main__":
    # FLASK_DEBUG=1 turns on the reloader and the in-browser debugger, which
    # can run code. Leave it off anywhere but your own machine.
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
