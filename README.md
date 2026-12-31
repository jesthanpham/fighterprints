# Fighterprints

[![tests](https://github.com/jesthanpham/fighterprints/actions/workflows/ci.yml/badge.svg)](https://github.com/jesthanpham/fighterprints/actions/workflows/ci.yml)

Live: https://fighterprints.benzpham.com (the pipeline re-runs in the cloud every Sunday)

A data pipeline that turns every UFC fighter's career into a generated fingerprint. It ingests the full UFC stats history (800+ events, 9,000+ fights, 42,000+ fighter-rounds), cleans and models it with tested dbt layers, works out which fighter each name refers to (the source files have names but no IDs), and publishes a data contract that a web page renders as an inked fingerprint. The pattern, ridge spacing and ink pressure come from the fighter's stats, and each UFC fight adds one mark.

![Khabib Nurmagomedov vs Max Holloway](docs/img/compare.jpg)

Khabib (Wrestler: loop pattern, no KO losses so no creases) vs Max Holloway (Brawler: tented arch, one crease): a 49% style match. The site opens in Forensic view, which shows the working. Switch it off for just the prints and the score.

## Run it

Requires Docker (OrbStack or Docker Desktop).

```bash
docker compose up -d --build
```

1. Open Dagster at http://localhost:3000 and materialize all assets (or run `docker compose exec dagster dagster asset materialize --select '*' -m ufc.orchestration.definitions`). The first load takes about a minute.
2. Open the app at http://localhost:8501 and pick any two fighters to see their prints and how similar they are.

The pipeline then refreshes itself every Sunday at 10:00 (Toronto time), after Saturday-night events.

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

Raw files are stored as immutable snapshots. Each file has to match an exact column list and can't shrink by more than 10% against the previous load, otherwise the load is refused and the old tables stay. dbt then types and dedupes the data and builds the marts in a staging schema. They are only published to the live schema if every error-severity test passes, so a failing check never reaches the app. The checks are 51 dbt data tests, 9 dbt unit tests and a Dagster freshness check on the upstream repo.

Each fight appearance is matched to a fighter ID by exact name, aliases, normalized name, fuzzy match and the fighter-details file, in that order. On the real data (18,100 appearances) 99.99% resolve and one doesn't. That is coverage (how many names got a fighter), not measured accuracy: there is no hand-labelled set to check the matches against. A fight already on the site keeps its fighter when a newcomer shares the name. Reproduce the numbers with `uv run python -m ufc.cli report`.

Stage-by-stage detail, the publish mechanics, the full identity-resolution rules and results, how prints are drawn and how similarity is scored are in [docs/pipeline.md](docs/pipeline.md).

## Reading the page

Each print is grown in the browser from a ridge-direction field and inked. Pattern type comes from the fighter's style archetype, ridge spacing from strikes landed per minute, ink pressure from finish rate, and creases from KO/TKO losses. There is one ridge mark per UFC fight. The full list is in [docs/pipeline.md](docs/pipeline.md#how-a-print-is-drawn).

The similarity score is 100 minus the average gap between two fighters' UFC-wide percentiles on 9 style stats, minus 10 if their style labels differ. Khabib vs Islam Makhachev scores 85%, Khabib vs Max Holloway 49%. It measures how two fighters fight, not how alike the drawings look.

## In the cloud

It runs on [Railway](https://railway.com) as three services: Postgres, plus two built from the same Docker image:

- Postgres: the warehouse (snapshots, source tables, dbt layers and Dagster's run history). Always on.
- web: the public site (`UFC_ROLE=web`). Always on.
- pipeline: one full Dagster run, every asset and check, then it exits (`UFC_ROLE=pipeline`). Railway cron, Sundays 15:00 UTC (10:00 in Toronto, 11:00 in summer).

Deploy with `./scripts/deploy.sh`, which uploads the committed code to both services. Railway's Cron Runs tab shows the schedule, past runs and a Run now button.

The database has no public address. Only the two services inside Railway's private network can reach it. To explore the pipeline in Dagster's UI, run the stack locally with `docker compose up`.

## Layout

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

There are 146 pytest tests and 15 JavaScript tests. The pytest suite runs the real loaders, identity resolution and the full dbt build against small fixture CSVs that reproduce the upstream quirks: duplicate names, misspellings, a fight listed under two events, blank rows, decimal-formatted counts and missing reach or stance.

The tests use a separate `ufc_test` database on port 5433. `docker compose` creates it only when Postgres starts on an empty volume. On an existing volume, run `docker compose exec postgres psql -U ufc -d ufc -c "create database ufc_test"` once. To point them at another Postgres, set `UFC_TEST_DATABASE_URL` (and `UFC_DB_PORT`/`UFC_DB_HOST` for dbt).

## Data

Fight data comes from [UFCStats.com](http://ufcstats.com), via the community extract [Greco1899/scrape_ufc_stats](https://github.com/Greco1899/scrape_ufc_stats) (GPL-3.0). UFCStats now serves a bot check to automated clients, so the project consumes the published extract instead of scraping. No data is committed to this repo. The pipeline downloads it.
