# Fighterprints

[![tests](https://github.com/jesthanpham/fighterprints/actions/workflows/ci.yml/badge.svg)](https://github.com/jesthanpham/fighterprints/actions/workflows/ci.yml)

**A data pipeline that turns every UFC fighter's career into a generated fingerprint.**

**Live:** https://fighterprints.up.railway.app · the pipeline re-runs in the cloud every Sunday.

It ingests the full UFC stats history (800+ events, 9,000+ fights, 42,000+ fighter-rounds), cleans and models it with tested dbt layers, resolves who's who across files that only name fighters, and publishes a data contract that a web page renders into a realistic inked fingerprint. Every ridge on the print traces back to a row in the database.

![Khabib Nurmagomedov vs Max Holloway](docs/img/compare.jpg)

*Khabib (Wrestler: loop pattern, no KO losses so no creases) vs Max Holloway (Brawler: tented arch, one crease): a 49% style match. The site opens in **Forensic view**, which shows the working (below); switch it off for just the prints and the score.*

---

## Run it

Requires Docker (OrbStack or Docker Desktop).

```bash
docker compose up -d --build
```

Then:

1. Open Dagster at http://localhost:3000 and materialize all assets (or run `docker compose exec dagster dagster asset materialize --select '*' -m ufc.orchestration.definitions`). The first load takes about a minute.
2. Open the app at http://localhost:8501 and pick any two fighters to see their prints and how similar they are.

The pipeline then refreshes itself every Sunday at 10:00 (Toronto time), after Saturday-night events.

## In the cloud

It runs on [Railway](https://railway.com) as three services built from the same Docker image:

| Service | What it does | When |
|---|---|---|
| **Postgres** | The warehouse: snapshots, source tables, dbt layers, and Dagster's run history | Always on |
| **web** | The public site (`UFC_ROLE=web`) | Always on |
| **pipeline** | One full Dagster run, every asset and check, then exits (`UFC_ROLE=pipeline`) | Railway cron, Sundays 15:00 UTC (10:00 in Toronto, 11:00 in summer) |

Deploy with `./scripts/deploy.sh` (it uploads the committed code to both services). Railway's **Cron Runs** tab shows the schedule, past runs and a **Run now** button.

The database has no public address: only the two services inside Railway's private network can reach it. To explore the pipeline in Dagster's UI, run the same stack locally with `docker compose up` (see **Run it**).

## How the pipeline works

```mermaid
flowchart LR
    GH["GitHub: community extract<br/>6 CSVs, refreshed every few days"] -->|download + retries| RAW["raw.file_snapshots<br/>every version, immutable"]
    RAW -->|header contract<br/>shrink guard| SRC["src.* (6 tables)<br/>latest version, all text"]
    SRC -->|identity resolution| ID["src.fighter_identity<br/>name in a fight → fighter_id"]
    SRC --> STG
    ID --> STG["dbt staging<br/>typed, deduped, parsed"]
    STG --> INT["dbt intermediate<br/>one row per fighter per fight"]
    INT --> MARTS["marts_staging<br/>career stats, archetypes,<br/>print contract, all tested"]
    MARTS -->|publish only if every<br/>error test passed| LIVE["marts (live)"]
    LIVE --> APP["Streamlit page<br/>two prints + similarity %"]
```

| Stage | What it does | Why it matters |
|---|---|---|
| **Download** | Fetches the 6 CSVs and the upstream commit SHA. Makes up to 3 attempts per request (2 retries) with exponential backoff. | A flaky network doesn't fail the run. |
| **Snapshots** | Stores each *distinct* version of each file (by SHA-256). Re-fetching unchanged data is a no-op. | Full history, idempotent reruns, and the raw data can always be reprocessed. |
| **Header contract** | Each file has an exact expected column list. A renamed or missing column fails loudly. | Upstream schema changes are caught instead of loading garbage. |
| **Shrink guard** | Refuses a file with fewer than 90% of the previous load's rows. The old table stays in place. All 6 files are checked first and loaded in one transaction, so a failure in any file leaves every table as it was. | A truncated or broken upstream file can't wipe good data. |
| **Identity resolution** | Matches every "name in a fight" to a fighter ID (details below). | The stats files have **no fighter IDs**, and some names are shared. |
| **dbt staging** | Trims text, turns `--`/`---`/empty into NULL, splits `"11 of 25"`, converts `"3:45"` to seconds, dedupes fights listed under two event names, computes elapsed fight time from formats like `5 Rnd (5-5-5-5-5)`. The heavily reused models are tables, not views, which cut a full dbt build on the real data from about 90 s to 8 s. | Messy text becomes typed, trustworthy columns. |
| **dbt marts** | Career rates (per minute / per 15 min), accuracy and defense, finish rate, rule-based style archetypes, UFC-wide style percentiles, and the renderer contract. | One clean, tested data product for the app. |
| **Publish** | Moves the freshly built and tested marts from `marts_staging` into the live `marts` schema in one transaction. | A failing check can't put bad data in front of the app, and the app never sees a half-updated set. |
| **Fight order and rematches** | Fights on the same night follow their position on the upstream card. A bout fought twice on one card (Sakuraba vs Silveira, UFC Ultimate Japan) gets each fight's own stats. | Early tournaments had up to four fights a night, so order and pairing can't come from the date and names alone. |
| **Checks** | 51 dbt data tests (keys and model grains, foreign keys, fights with no matching event, landed ≤ attempted, 2 fighters per fight, strike splits add up, a loss on a one-night tournament card is that fighter's last fight of the night, unresolved-name rate, data freshness), 9 dbt unit tests on parsing, fight order, rematches and percentiles, and a Dagster freshness check on the upstream repo. | Problems show up as failed or warning checks. A failed check on an early layer stops the tables after it from being rebuilt. The marts are built and checked in a staging schema and only published if every error-severity check passed (below); a check that only warns does not block publishing. |

### Publishing the marts

dbt builds and tests the marts in `marts_staging`, not in `marts`. If any error-severity test fails (or any model fails to build), the run fails and the live `marts` stay exactly as they were. If everything passes, one transaction moves the five staged tables into `marts` and moves the old ones out, and they are dropped afterwards. A query on the live marts sees the old set or the new set. Two queries in a row can straddle a publish, so a page that reads several marts in separate queries can see one old and one new for a moment.

- The dbt layers before the marts (`staging`, `intermediate`) are still rebuilt in place. They are not what the app reads.
- Three things publish: the Dagster `dbt_assets` step (so the Docker `pipeline` role and the weekly schedule), `python -m ufc.cli all`, and `python -m ufc.cli build` (dbt and publish only). Selecting some marts but not all in Dagster is refused, because they are published together.
- A `dbt build` run by hand writes `marts_staging` and never touches `marts`. Nothing is published until one of the commands above runs.
- Only one build runs at a time (a Postgres advisory lock); a second one stops at once without touching anything, so it can't drop or publish the first one's staging tables.
- A run starts by dropping `marts_staging` and `marts_old`, so what a crashed run left behind is cleaned up. A crash during the move rolls it back. A crash after it leaves only `marts_old`, which the next run removes.
- The move needs every live mart to itself for a few milliseconds. If a reader's query holds one, the attempt rolls back and is retried; after 10 tries, 5 more tries queue for the locks (up to 3 s each) and then it fails without changing anything.
- Grants: each new table gets the privileges of the table it replaces, or, for a mart that did not exist, the schema's default privileges. For a read-only role for the app, grant `usage` on `marts` and `select` on its tables once, and add `alter default privileges for role ufc in schema marts grant select on tables to <role>` for marts added later. The role needs no access to `marts_staging`. The compose file and `postgres-init.sql` create no such role: the app connects with the same user as the pipeline.
- Views or other objects outside `marts` that read a live mart would keep reading the old table, so the publish refuses to run while there are any. There are none today.
- Upgrading needs nothing: on the first run the existing `marts` tables are replaced by the staged ones.

### Identity resolution

The stats files name fighters but don't identify them, and names collide: there are two Bruno Silvas (a 125 lb flyweight and a 185 lb middleweight). Each appearance is resolved in order:

1. **Exact name.** If several fighters share it, pick the one whose weight matches the bout's division, then the one of fighting age on the event date, then the one listed clearly nearest that weight (at least 20 lb nearer than the next).
2. **Manual aliases** for nicknames rules can't guess (`"Patricio Pitbull"` → Patricio Freire), in [`aliases.csv`](src/ufc/identity/aliases.csv).
3. **Normalized name:** accents, hyphens and suffixes removed (`"Kai Kamaka III"` → `"kai kamaka"`).
4. **Fuzzy match** (≥ 92 similarity) within the same weight class (`"Rafael Cerquiera"` → Rafael Cerqueira).
5. **Details-file name.** The fighter-details file lists first and last names with the same fighter IDs. If the written name equals exactly one fighter's name there, that fighter is the match (`"Tina Black"`). It never fires when the heights file already has several fighters of that name, and when several IDs share the name in the details file it only picks one if each ID's heights-file name agrees with its details name, using the tie-break from step 1. It runs last, so it can only add matches.
6. Otherwise **unresolved**: recorded, warned about, and excluded from fingerprints.

Five of the IDs this tier resolves appear in the heights file under a different person's name and attributes (the ID for `"Tyrell Fortune"` is listed there as Regina Malpica, 125 lb). For an ID that only the details tier matched, and whose two names do not agree, the fighter is shown under the details name and the heights-file weight, reach, stance, height and birth date are left empty, so the print uses its flagged defaults. Two names agree when they are the same letters in any order or spacing, share two name parts (a part may be the start of the other: `Ben`/`Benjamin`), or are spelled almost the same. Sharing only a given name does not count. An ID that the fights file already backs by an exact, alias, normalized or fuzzy match is never changed.

Results on the real data (18,100 fighter appearances, as of the latest event in the data, 2026-12-12):

| exact | exact + weight | exact + age | exact + nearest weight | alias | normalized | fuzzy | details | unresolved |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 17,984 | 51 | 1 | 1 | 23 | 26 | 4 | 9 | **1 (0.006%)** |

- 99.4% (17,984 of 18,100) match on the plain name; 99.99% resolve overall.
- 116 appearances needed more than a plain name match; the fallback tiers resolved 115 of them.
- The 9 appearances the details tier resolved belong to 6 fighters. The upstream heights file lists five of them under another person's name. The one unresolved appearance, "Matthieu Letho-Duclos", is "Matthieu Duclos" in both upstream files.

Reproduce these numbers against your local database with `uv run python -m ufc.cli report`.

The page checks its database connection on every load and reconnects by itself after a restart.

## How to read a print

Each fighter's print is grown live in the browser: a ridge-direction field (the Sherlock-Monro model from fingerprint science) is filtered with oriented Gabor filters until ridges form out of seeded noise, then "inked". Every visual feature comes from the data:

| What you see | What drives it |
|---|---|
| Pattern type | Style archetype: Striker = whorl, Wrestler = loop, Grappler = double loop, Brawler = tented arch, Balanced = plain arch |
| Ridge spacing | Pace: significant strikes landed per minute (busier = tighter) |
| Ink pressure | Finish rate (finishers leave bold prints) |
| Worn, broken ridges | Significant strikes absorbed per minute |
| Creases | One per KO/TKO loss |
| Ridge marks | One per UFC fight, spiralling out from the core like tree rings |
| Left or right hand | Stance: southpaws leave a mirrored left-hand print |
| Core height | Share of strikes aimed at the head |
| Print size | Reach |
| Fine details | Seeded from the fighter's ID: deterministic and unique |

When you pick a fighter, a pen first traces the print's actual ridge edges (found by marching squares over the ridge field), working out from the core, then the ink settles in.

Missing reach or stance (common for early-era fighters) falls back to a flagged default, so a print never fails.

## How similarity is scored

Each fighter is placed on 9 style dimensions as a **UFC-wide percentile** (the share of established fighters at or below them): striking volume, strikes absorbed, accuracy, defense, takedowns, control time, submission attempts, finish rate and where they aim (share of strikes to the head). Percentiles put very different stats on the same 0–100 scale, so no single stat dominates.

**Similarity = 100 − the average percentile gap**, minus 10 if their style labels differ. Fighters without enough round stats to compare on at least 4 dimensions get no score. For example, Khabib vs Islam Makhachev scores 85%, Khabib vs Max Holloway 49%. The site labels it **style match**: it measures how two fighters fight, not how alike the drawings look.

## Forensic view

The site opens in **Forensic view**, the audit trail. The checkbox beside the score switches it off, leaving just two prints and one number:

- **Every fight appears as a mark** on the print. Shape shows the result (circle win, square loss, diamond draw or no contest) and colour the method (red KO/TKO, blue submission, grey decision).
- **Hovering a mark** (magnifying-glass cursor) names the fight behind it: opponent, event, date, round and time.
- **How each print is made:** a table of every print feature, the stat that drives it and both fighters' values, with missing stats shown as the default that stood in.
- **How the style match is made:** each style stat's UFC percentile for both fighters and the gap, then the average gap, the style-label penalty and the final score.

Both tables come from the same code that draws the prints and computes the score (`explainRows` in the renderer, `match_breakdown` in `app/data.py`), so the explanation can't drift from what's shown.

## Project layout

```
src/ufc/ingest/         download, snapshots, header contract, shrink guard, load
src/ufc/identity/       fighter identity resolution + aliases
src/ufc/orchestration/  Dagster assets, freshness check, weekly schedule
src/ufc/publish.py      write-audit-publish: staging schema, atomic publish of the marts
src/ufc/cli.py          run without Dagster: python -m ufc.cli all
dbt/                    staging → intermediate → marts, unit tests and data tests
app/                    Streamlit page + the fingerprint renderer (JavaScript)
tests/                  pytest suite with fixture CSVs that reproduce every real quirk
```

## Tests

```bash
docker compose up -d postgres
uv run pytest
node --test 'app/components/fingerprint/*.test.mjs'
```

The tests use a separate `ufc_test` database on port 5433. `docker compose` creates it only when Postgres starts on an empty volume; on an existing volume, run `docker compose exec postgres psql -U ufc -d ufc -c "create database ufc_test"` once. To point them at another Postgres, set `UFC_TEST_DATABASE_URL` (and `UFC_DB_PORT`/`UFC_DB_HOST` for dbt).

The suite has 134 pytest tests and 15 JavaScript tests. The pytest suite runs the real loaders, identity resolution and the full dbt build against small fixture CSVs that reproduce the upstream quirks: duplicate names, misspellings, a fight listed under two events, blank rows, decimal-formatted counts and missing reach or stance.

## Data and credits

- Fight data comes from [UFCStats.com](http://ufcstats.com), via the community extract [Greco1899/scrape_ufc_stats](https://github.com/Greco1899/scrape_ufc_stats) (GPL-3.0).
- **Why not scrape UFCStats directly?** The site now serves a bot check to automated clients. This project respects that and consumes a published extract instead, which is also how data usually moves between teams: one system exports, another loads, validates and models it.
- No data is committed to this repo; the pipeline downloads it.
