"""Write-audit-publish: the marts go live only if every error-severity test passed, and all at once."""

import shutil
import threading
import time
from pathlib import Path

import psycopg
import pytest
from dagster import AssetKey, materialize
from dagster_dbt import DbtCliResource

from tests.conftest import TEST_DATABASE_URL
from tests.helpers import DBT_DIR, build_marts, dbt, load_fixture_csvs
from tests.test_orchestration import FixtureSource
from ufc.identity.job import build_identity
from ufc.orchestration.definitions import (
    PostgresResource,
    dbt_project,
    fighter_identity,
    raw_snapshots,
    src_tables,
    ufc_dbt_models,
)
from ufc.publish import (
    LIVE,
    OLD,
    STAGING,
    BuildFailed,
    PublishError,
    build_and_publish,
    mart_names,
    publish_marts,
    reset_staging,
)


@pytest.fixture(autouse=True)
def _clean_transaction(_conn):
    _conn.rollback()


MARTS = mart_names(Path(DBT_DIR) / "target" / "manifest.json")


def tables(conn, schema):
    return sorted(r[0] for r in conn.execute(
        "select table_name from information_schema.tables where table_schema = %s", (schema,)))


def contents(conn):
    """Every live mart's rows, as text, in a fixed order: equal before and after means the marts did not change."""
    return {
        name: conn.execute(f"select coalesce(jsonb_agg(t order by t::text)::text, '') from marts.{name} t").fetchone()[0]
        for name in tables(conn, LIVE)
    }


@pytest.fixture
def broken_project(tmp_path):
    """A copy of the dbt project in which one mart writes a result no test allows."""
    project = tmp_path / "dbt"
    shutil.copytree(DBT_DIR, project, ignore=shutil.ignore_patterns("target", "logs", "dbt_packages"))
    model = project / "models" / "marts" / "fighter_fight_timeline.sql"
    model.write_text(model.read_text().replace("    result,", "    'X' as result,"))
    assert "'X' as result" in model.read_text()
    return project


def build_broken(conn, project):
    build_and_publish(conn, project, ["--target", "test"])


def test_the_marts_are_the_ones_in_the_project():
    assert MARTS == [
        "fighter_career_stats", "fighter_fight_timeline", "fighter_fingerprint",
        "fighter_print_params", "fighter_style_vector",
    ]


def test_a_good_run_publishes_every_mart_and_leaves_no_staging(built_marts):
    assert tables(built_marts, LIVE) == MARTS
    assert tables(built_marts, STAGING) == []
    assert tables(built_marts, OLD) == []
    assert built_marts.execute("select count(*) from marts.fighter_print_params").fetchone()[0] == 7


def test_a_failing_test_leaves_every_live_mart_exactly_as_it_was(built_marts, broken_project):
    before = contents(built_marts)
    assert before and all(before.values())
    with pytest.raises(BuildFailed):
        build_broken(built_marts, broken_project)
    assert contents(built_marts) == before
    # the bad mart was built and caught in staging; it never reached the live schema
    assert "X" in {r[0] for r in built_marts.execute("select result from marts_staging.fighter_fight_timeline")}
    assert "X" not in {r[0] for r in built_marts.execute("select result from marts.fighter_fight_timeline")}


def test_the_run_after_a_failed_one_starts_clean_and_publishes(built_marts, broken_project):
    with pytest.raises(BuildFailed):
        build_broken(built_marts, broken_project)
    assert tables(built_marts, STAGING)  # what the failed run left
    build_marts(built_marts)  # the model is fixed
    assert tables(built_marts, LIVE) == MARTS and tables(built_marts, STAGING) == []
    assert "X" not in {r[0] for r in built_marts.execute("select result from marts.fighter_fight_timeline")}


def test_a_warn_only_test_failure_does_not_block_publishing(built_marts):
    # assert_recent_event is warn-only and the fixture data is old, so every good run already proves it; make it explicit
    assert built_marts.execute("select count(*) from marts.fighter_print_params").fetchone()[0] > 0
    assert built_marts.execute("select max(event_date) < now() - interval '30 days' from staging.stg_events").fetchone()[0]


def test_a_hand_run_dbt_build_writes_staging_and_never_the_live_marts(built_marts):
    before = contents(built_marts)
    assert dbt("build")
    built_marts.rollback()
    assert contents(built_marts) == before
    assert tables(built_marts, STAGING) == MARTS


def test_leftovers_from_a_crashed_run_are_cleaned_up(built_marts):
    before = contents(built_marts)
    built_marts.execute("drop schema if exists marts_staging cascade")
    built_marts.execute("create schema marts_staging")
    built_marts.execute("create table marts_staging.fighter_print_params as select 1 as half_built")
    built_marts.execute("create table marts_staging.fighter_print_params__dbt_tmp as select 1 as x")
    built_marts.execute("create schema marts_old")
    built_marts.execute("create table marts_old.fighter_career_stats as select 1 as old_copy")
    built_marts.commit()
    build_marts(built_marts)
    assert tables(built_marts, STAGING) == [] and tables(built_marts, OLD) == []
    assert tables(built_marts, LIVE) == MARTS
    assert contents(built_marts) == before  # same data, rebuilt


def test_publish_refuses_a_partial_staging_schema(built_marts):
    before = contents(built_marts)
    reset_staging(built_marts)
    built_marts.execute("create table marts_staging.fighter_print_params as select 1 as only_one")
    built_marts.commit()
    with pytest.raises(PublishError, match="has no"):
        publish_marts(built_marts, MARTS)
    assert contents(built_marts) == before


def test_first_run_on_an_empty_database_and_a_removed_mart(db):
    load_fixture_csvs(db)
    build_identity(db)
    build_marts(db)  # no marts schema at all before this
    assert tables(db, LIVE) == MARTS
    db.execute("drop table marts.fighter_style_vector")  # a mart someone dropped from the live schema
    db.commit()
    build_marts(db)
    assert tables(db, LIVE) == MARTS
    db.execute("create table marts.retired_mart as select 1 as x")  # a mart the project no longer defines
    db.commit()
    build_marts(db)
    assert tables(db, LIVE) == MARTS


def test_an_old_layout_deployment_upgrades_with_no_manual_step(db):
    """Before this change dbt built straight into marts: tables there, no staging schema, grants on them."""
    load_fixture_csvs(db)
    build_identity(db)
    build_marts(db)
    assert tables(db, LIVE) == MARTS and tables(db, STAGING) == []  # as the old layout: tables in marts, nothing else
    build_marts(db)
    assert tables(db, LIVE) == MARTS and tables(db, STAGING) == []


READER = "ufc_reader_test"
READER_URL = TEST_DATABASE_URL.replace("ufc:ufc@", f"{READER}:reader@")


@pytest.fixture
def reader_role(db):
    """A read-only role like the one a deployment could give the web app."""
    db.execute(f"drop owned by {READER}") if db.execute("select 1 from pg_roles where rolname = %s", (READER,)).fetchone() else None
    db.execute(f"drop role if exists {READER}")
    db.execute(f"create role {READER} login password 'reader'")
    db.commit()
    yield READER
    db.rollback()
    db.execute(f"drop owned by {READER}")
    db.execute(f"drop role {READER}")
    db.commit()


def reader_can_read(conn_url) -> bool:
    with psycopg.connect(conn_url, autocommit=True) as r:
        return all(r.execute(f"select count(*) from marts.{m}").fetchone()[0] > 0 for m in MARTS)


def test_a_read_only_role_still_reads_after_every_publish(db, reader_role):
    load_fixture_csvs(db)
    build_identity(db)
    build_marts(db)
    db.execute(f"grant usage on schema marts to {READER}")
    db.execute(f"grant select on all tables in schema marts to {READER}")
    db.commit()
    assert reader_can_read(READER_URL)
    build_marts(db)
    assert reader_can_read(READER_URL)
    build_marts(db)
    assert reader_can_read(READER_URL)
    # and not more than it was given
    with psycopg.connect(READER_URL, autocommit=True) as r, pytest.raises(psycopg.errors.InsufficientPrivilege):
        r.execute("delete from marts.fighter_print_params")


def test_new_tables_get_the_schemas_default_privileges(db, reader_role):
    """A mart added to the project (or a first run after the schema was prepared) gets what `alter default privileges` says."""
    load_fixture_csvs(db)
    build_identity(db)
    db.execute("create schema marts")
    db.execute(f"grant usage on schema marts to {READER}")
    db.execute(f"alter default privileges in schema marts grant select on tables to {READER}")
    db.commit()
    build_marts(db)
    assert reader_can_read(READER_URL)


def test_a_view_that_reads_a_live_mart_stops_the_publish(built_marts):
    built_marts.execute("create view public.uses_marts as select * from marts.fighter_print_params")
    built_marts.commit()
    before = contents(built_marts)
    try:
        with pytest.raises(PublishError, match="uses_marts"):
            build_marts(built_marts)
        assert contents(built_marts) == before
    finally:
        built_marts.rollback()
        built_marts.execute("drop view public.uses_marts")
        built_marts.commit()


def stage_set(conn, version: int, names=("a", "b", "c")):
    reset_staging(conn)
    for n in names:
        conn.execute(f"create table marts_staging.{n} as select {version} as v from generate_series(1, 50)")
    conn.commit()


def test_a_reader_polling_during_publishes_never_errors_or_sees_mixed_versions(db):
    names = ("a", "b", "c")
    stage_set(db, 0, names)
    publish_marts(db, names)
    stop, seen, errors = threading.Event(), set(), []

    def poll():
        try:
            with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as r:
                while not stop.is_set():
                    # one statement over every mart: it must see one version of the whole set
                    row = r.execute(
                        "select (select max(v) from marts.a), (select max(v) from marts.b), (select max(v) from marts.c),"
                        " (select count(*) from information_schema.tables where table_schema = 'marts')"
                    ).fetchone()
                    seen.add(row[:3])
                    if len(set(row[:3])) != 1 or row[3] != 3:
                        errors.append(row)
                    time.sleep(0.002)
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    readers = [threading.Thread(target=poll) for _ in range(4)]
    for t in readers:
        t.start()
    for version in range(1, 16):
        stage_set(db, version, names)
        publish_marts(db, names)
    stop.set()
    for t in readers:
        t.join()
    assert errors == []
    assert len(seen) > 3  # the readers really did run across several publishes
    assert db.execute("select max(v) from marts.a").fetchone()[0] == 15


def test_publish_waits_for_a_reader_holding_a_mart_then_goes_through(db):
    names = ("a", "b")
    stage_set(db, 0, names)
    publish_marts(db, names)
    stage_set(db, 1, names)
    holder = psycopg.connect(TEST_DATABASE_URL)  # a long-running reader: an open transaction that has read marts.a
    holder.execute("select count(*) from marts.a")
    threading.Timer(1.5, holder.rollback).start()
    started = time.monotonic()
    publish_marts(db, names, attempts=20, lock_timeout_ms=500, nowait_attempts=3)
    assert time.monotonic() - started >= 1.0
    assert db.execute("select max(v) from marts.a").fetchone()[0] == 1
    holder.close()


def test_publish_gives_up_without_changing_anything_if_a_reader_never_lets_go(db):
    names = ("a", "b")
    stage_set(db, 0, names)
    publish_marts(db, names)
    stage_set(db, 1, names)
    holder = psycopg.connect(TEST_DATABASE_URL)
    holder.execute("select count(*) from marts.b")
    try:
        with pytest.raises(PublishError, match="stayed busy"):
            publish_marts(db, names, attempts=3, lock_timeout_ms=200, nowait_attempts=1)
        assert db.execute("select max(v) from marts.a").fetchone()[0] == 0
        assert tables(db, LIVE) == ["a", "b"]
    finally:
        holder.close()


def dagster_resources(project=dbt_project):
    return {"source": FixtureSource(), "db": PostgresResource(url=TEST_DATABASE_URL),
            "dbt": DbtCliResource(project_dir=project, target="test")}


ALL = [raw_snapshots, src_tables, fighter_identity, ufc_dbt_models]


def test_the_dagster_run_publishes_the_marts(db):
    assert materialize(ALL, resources=dagster_resources()).success
    assert tables(db, LIVE) == MARTS and tables(db, STAGING) == []


def test_a_dagster_run_with_a_failing_mart_test_fails_and_leaves_the_live_marts_alone(db, broken_project):
    assert materialize(ALL, resources=dagster_resources()).success
    before = contents(db)
    result = materialize(ALL, resources=dagster_resources(broken_project), raise_on_error=False)
    assert not result.success
    db.rollback()
    assert contents(db) == before
    assert tables(db, LIVE) == MARTS


def test_a_dagster_run_that_selects_only_some_marts_is_refused_and_changes_nothing(db):
    assert materialize(ALL, resources=dagster_resources()).success
    before = contents(db)
    one = materialize([ufc_dbt_models], selection=[AssetKey(["marts", "fighter_print_params"])],
                      resources=dagster_resources(), raise_on_error=False)
    assert not one.success
    db.rollback()
    assert contents(db) == before


def hold_build_lock():
    """Another run in progress: a second session holding the build lock."""
    other = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
    assert other.execute("select pg_try_advisory_lock(hashtext('ufc.publish'))").fetchone()[0]
    return other


def test_a_second_run_does_not_touch_staging_while_another_run_is_building(built_marts):
    built_marts.execute("create schema if not exists marts_staging")
    built_marts.execute("create table marts_staging.sentinel as select 1 as x")
    built_marts.commit()
    before = contents(built_marts)
    other = hold_build_lock()
    try:
        with pytest.raises(PublishError, match="another"):
            build_and_publish(built_marts, DBT_DIR, ["--target", "test"])
        built_marts.rollback()
        assert tables(built_marts, STAGING) == ["sentinel"]
        assert contents(built_marts) == before
    finally:
        other.close()
        built_marts.execute("drop schema if exists marts_staging cascade")
        built_marts.commit()


def test_a_dagster_run_does_not_touch_staging_while_another_run_is_building(db):
    assert materialize(ALL, resources=dagster_resources()).success
    db.execute("create schema if not exists marts_staging")
    db.execute("create table marts_staging.sentinel as select 1 as x")
    db.commit()
    other = hold_build_lock()
    try:
        result = materialize([ufc_dbt_models], resources=dagster_resources(), raise_on_error=False)
        assert not result.success
        db.rollback()
        assert tables(db, STAGING) == ["sentinel"]
    finally:
        other.close()
