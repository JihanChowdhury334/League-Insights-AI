# Design notes

How League Insights AI turns a Riot ID into a season summary, and why it works
the way it does.

## The path of one search

```
browser ──► /get-stats ──────────► Riot: account, match list, new matches ──► match
        ──► /process-timelines ──► Riot: timeline and match, per game ──────► match_timeline_summary
        ──► /get-timeline-stats ─► reads match_timeline_summary
        ──► /generate-recap ─────► reads both, then asks Claude on AWS Bedrock
```

| File | Holds |
|---|---|
| `backend/riot.py` | Riot keys, regional routing, retries and rate limits |
| `backend/analytics.py` | Every calculation. No Flask, database or network |
| `backend/recap.py` | The prompt, the answer's schema and its parser |
| `backend/app.py` | Tables, fetching, storing and the endpoints |

The calculations used to live inside the endpoints: one was 660 lines long, and
the timeline summary existed twice. When they moved into `analytics.py`, the
old and new versions were run on the same 120 generated games and every number
was compared. The only differences were the ones listed under "Bugs fixed".

## Decisions

**A match row belongs to a player.** The key of `match` is `(id, puuid)`. It
was `id` alone, which cannot store a game that two searched players shared.
The second player's insert failed 50 rows at a time, and the error was only
printed.

**Compare the whole year, not "since the last match".** The first version asked
Riot only for games newer than the newest stored one. A game that failed to
load was then skipped for good as soon as a newer one was stored. Now the
year's match ids (100 per request) are compared with the stored ones, so gaps
fill in on the next visit. The cost is a few extra list requests per search.

**Writes replace on conflict.** Two people can search the same player at once.
Both runs produce the same rows, so the second write is harmless.

**Stored analysis has a version.** Raw timelines are far larger than their
summaries and are not kept. When a formula changes, `ANALYSIS_VERSION` goes up
and older rows are analysed again on the player's next visit. Until then they
are only shown if there is nothing newer, because averaging two formulas
together would mean nothing.

**Known players work without Riot.** Riot development keys expire after 24
hours. The `player` table remembers which account a Riot ID led to, so someone
searched before still gets their stored results, marked as incomplete. A "not
found" answer is respected and never covered up with stored data.

**A sample player ships with the site.** Its games are generated
(`backend/sample_data.py`), but they pass through the real `analytics.py`. The
result is a 31 KB file loaded on demand. A test fails if it is out of date.

## What the scores mean

The gold difference is the player's gold minus the average of the enemy team,
once a minute.

| Score | Definition |
|---|---|
| Early dominance | Average gold difference up to minute 10 |
| Midgame swing | Highest minus lowest gold difference, minutes 10 to 20 |
| Consistency | 100 when the gold difference never moves, 0 at a standard deviation of 1,500 gold |
| Roam score | Moves of more than 3,000 map units between frames, per ten frames |
| Comeback, throw... | Ahead or behind by 100 gold early, combined with the real result |

These are heuristics. The thresholds were picked by judgement and have not been
checked against rank or win rate. Roaming in particular favours junglers, whose
job is to move.

## Bugs fixed in December 2026

| What happened | Why |
|---|---|
| The second of two players who shared a game lost up to 50 matches | Primary key on the match id alone |
| Matches that failed to load were never tried again | Fetching started at the newest stored match |
| Nearly everyone was a "coinflip" with a consistency near 0 | Variance divided by 100 passes 100 at a swing of 100 gold |
| Lost games could count as "dominant wins" | The label came from the final gold difference, not the result |
| One malformed timeline failed the whole request | The error handler itself raised a `NameError` |
| The recap stopped working | AWS retired Claude 3 Haiku on 10 September 2026 |
| `flask db upgrade` failed on a new database | The first migration dropped a table that only Neon creates |
| Error messages could include internal details | Exception text was returned to the browser |

## Known limits

- A first search is one long request, up to several minutes. The next step
  would be a job queue with progress reporting. Until then the web server needs
  a long timeout.
- Nothing limits how often someone can search, so one visitor can use up the
  Riot rate limit for everyone.
- `/process-timelines` changes data but is a GET, kept so that existing
  clients work.
- The recap was tested against a stand-in for Bedrock. The request follows
  AWS's documentation for Claude Haiku 5.5, but has not been run live since
  the model changed.
