# League Insights AI

**Are you the problem?** Enter a Riot ID and see a year of League of Legends
games as statistics, a minute-by-minute playstyle analysis and an AI-written
season recap.

[![CI](https://github.com/JihanChowdhury334/League-Insights-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/JihanChowdhury334/League-Insights-AI/actions/workflows/ci.yml)
· [Live site](https://league-insights-ai.vercel.app/)
· [Design notes](docs/DESIGN.md)
· [API description](backend/openapi.json)

No Riot account? Choose **Try the sample player** on the home page. It needs no
key and no backend. The player is made up, and the site says so.

About 200 unique players were analysed in one month.

![Timeline analysis of the sample player](docs/timeline.jpg)

## What it does

- **Season statistics:** loads up to a year of matches from Riot, then reports
  kill participation, damage, gold and vision share, results by role, standout
  games and monthly trends.
- **Timeline analysis:** reads each game minute by minute to measure early
  leads, gold swings, roaming, comebacks and throws, and maps every kill.
- **AI recap:** Claude on AWS Bedrock writes strengths, weaknesses and one
  tip, using only the player's stored numbers.

<details>
<summary>More screenshots, from a real player's season</summary>

![Season statistics](gallery1.jpg)
![Standout games](gallery2.jpg)
![Timeline overview](gallery3.jpg)
![Playstyle identity](gallery4.jpg)
![Kill map](gallery5.jpg)
![AI recap](gallery6.jpg)

</details>

## How it is built

| Part | Technology |
|---|---|
| Front end | Next.js 16, React 19, TypeScript, Tailwind CSS, Recharts |
| Backend | Python, Flask, aiohttp, SQLAlchemy, Alembic |
| Data | PostgreSQL, Riot Match-V5 and Account-V1 |
| AI | Claude on AWS Bedrock, with the answer held to a JSON schema |
| Tests | pytest against PostgreSQL and a fake Riot, Playwright, GitHub Actions |

Parts worth a look:

- [`backend/riot.py`](backend/riot.py) finds a player's region, retries, and
  waits out Riot's rate limits.
- [`backend/analytics.py`](backend/analytics.py) holds every calculation, with
  no database or network code, so each number can be tested by hand.
- [`backend/tests/test_api.py`](backend/tests/test_api.py) covers expired keys,
  partial downloads and two players who shared a match.

[docs/DESIGN.md](docs/DESIGN.md) explains the decisions, what each score means,
the bugs found along the way and the known limits.

## Regions

League Insights AI supports every active Riot region. Match-V5 is served from
four *regional routing clusters*, and each platform maps to exactly one:

| Cluster | Platforms |
|---|---|
| `americas` | NA1, BR1, LA1 (LAN), LA2 (LAS) |
| `europe` | EUW1, EUN1 (EUNE), TR1, RU, ME1 |
| `asia` | KR, JP1 |
| `sea` | OC1 (OCE), PH2, SG2, TH2, TW2, VN2 |

Region is detected automatically — no manual input required.

### How detection works

Querying the wrong cluster does not return an error: it returns an **empty
match list**, which is indistinguishable from "this player has no games." So
detection tries these, most authoritative first:

1. **Explicit `region` parameter**, if the caller supplies one.
2. **The tagLine**, when it happens to name a region (`#EUW`, `#KR`).
   A tagLine is free text, so this is a hint only — `#Jihan` is just as valid.
3. **A cluster probe** — ask all four clusters for a single match ID and keep
   whichever one actually has data. Costs at most four requests, cached per
   player thereafter.

Both steps use **only Match-V5**, so detection never depends on an endpoint
outside the set every LoL key already needs. Step 3 is what makes the app
correct for a player on `#SomeVanityTag`, where the tagLine tells us nothing.

Account-V1's `region/by-game` endpoint would answer this in one request, but it
is **not used by default** — set `RIOT_USE_REGION_ENDPOINT=true` to enable it as
the first strategy and skip the probe.

> **Routing values differ per API.** Match-V5 serves `americas`/`europe`/`asia`/`sea`;
> Account-V1 serves `americas`/`europe`/`asia` — there is no `sea` for account
> lookups. Account data is global, so one host resolves any Riot ID.

The logic lives in [`backend/riot.py`](backend/riot.py) and is covered by
[`backend/tests/test_riot.py`](backend/tests/test_riot.py).

## Run it

You need Python 3.12, Node.js 22 and PostgreSQL. To see only the front end with
the sample player, skip to step 2.

**1. Backend**

```bash
cd backend
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # then fill it in
flask db upgrade
python app.py                     # http://localhost:5000
```

Get a Riot key at [developer.riotgames.com](https://developer.riotgames.com/).
A development key expires every 24 hours. To check a key, or to see how a player
is routed, run `python scripts/check_riot_key.py Faker KR1`. AWS credentials are
needed only for the recap.

**2. Front end**

```bash
cd frontend/my-app
npm install
NEXT_PUBLIC_API_URL=http://localhost:5000 npm run dev    # http://localhost:3000
```

**3. Tests**

```bash
# Backend. Without TEST_DATABASE_URL, the tests that need a database are skipped.
# They empty that database, and its name must contain "test".
cd backend
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://user:password@localhost:5432/league_test python -m pytest

# Front end, in a real browser
cd frontend/my-app
npx playwright install chromium
npm run build && npm run test:e2e
```

## Deploy

- **Front end (Vercel):** set the root directory to `frontend/my-app` and
  `NEXT_PUBLIC_API_URL` to the backend's address.
- **Backend (Railway, Render or similar):** set the root directory to `backend`,
  add the variables from `.env.example`, and start it with
  `gunicorn app:app --timeout 600`. A first search can take minutes, and
  gunicorn stops a request after 30 seconds by default.
- **Database:** back it up, then run `flask db upgrade`. The app never changes
  the schema itself. It also works without the December 2026 update, with less:
  a match is kept for only one of the searched players who shared it, stored
  players cannot be shown while Riot is down, and old timeline scores stay as
  they were.

## API

| Endpoint | Does |
|---|---|
| `GET /get-stats` | Loads new matches, then summarises every stored one |
| `GET /process-timelines` | Analyses the timelines of stored matches |
| `GET /get-timeline-stats` | Summarises the analysed timelines |
| `POST /generate-recap` | Writes the AI recap |
| `GET /health` | Reports what is configured, without showing secrets |

The full description is in [`backend/openapi.json`](backend/openapi.json). The
tests check real answers against it.

## License

MIT. See [LICENSE](LICENSE).

League Insights AI isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
