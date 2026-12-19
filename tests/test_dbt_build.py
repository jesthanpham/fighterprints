from tests.helpers import dbt, fixture_bytes, load_fixture_csvs, snapshot
from ufc.config import FILES
from ufc.identity.job import build_identity
from ufc.ingest.load import load_latest


def test_staging_on_fixtures(db):
    load_fixture_csvs(db)
    build_identity(db)
    assert dbt("build", "--select", "staging", "--indirect-selection", "cautious")
    db.rollback()
    assert db.execute("select count(*) from staging.stg_fights").fetchone()[0] == 4
    method, elapsed = db.execute(
        "select method_group, elapsed_s from staging.stg_fights where fight_id = 'f1'"
    ).fetchone()
    assert (method, elapsed) == ("KO_TKO", 150)
    # f4's stats are listed under the "Noche UFC" event name: still one row per fighter per round
    assert db.execute(
        "select count(*) from staging.stg_fight_round_stats where fight_id = 'f4'"
    ).fetchone()[0] == 6
    # the blank upstream row is dropped; 18 real rows remain
    assert db.execute("select count(*) from staging.stg_fight_round_stats").fetchone()[0] == 18


def test_changed_files_reload_under_existing_dbt_views(db):
    """The weekly refresh: new upstream data arrives after dbt has built views on the src tables."""
    load_fixture_csvs(db)
    build_identity(db)
    assert dbt("build", "--select", "staging", "--indirect-selection", "cautious")
    db.rollback()

    new_event = b'UFC 301: New vs. Newer,http://ufcstats.com/event-details/e301,"May 04, 2024","Rio de Janeiro, Brazil"'
    for name in FILES:
        content = fixture_bytes(name).rstrip()
        extra = new_event if name == "ufc_event_details" else content.splitlines()[-1]
        snapshot(db, name, content + b"\n" + extra + b"\n")
        result = load_latest(db, name)
        assert result.skipped is False
        assert result.row_count == result.previous_row_count + 1
        # the new version replaces the old one rather than piling on top of it
        assert db.execute(f"select count(*) from src.{name}").fetchone()[0] == result.row_count

    # the existing views survive and read the new data
    assert db.execute(
        "select event_name from staging.stg_events where event_id = 'e301'"
    ).fetchone() == ("UFC 301: New vs. Newer",)


def test_grain_test_catches_a_duplicated_fight(db):
    """The unique_combination test fails when a fighter's timeline repeats a fight_seq (a join fan-out)."""
    load_fixture_csvs(db)
    build_identity(db)
    assert dbt("build", "--select", "+fighter_fight_timeline", "--indirect-selection", "cautious")
    db.rollback()
    db.execute("insert into marts_staging.fighter_fight_timeline select * from marts_staging.fighter_fight_timeline limit 1")
    db.commit()
    assert not dbt("test", "--select", "fighter_fight_timeline,test_name:unique_combination")


def test_build_replaces_existing_views_with_tables(db):
    """Databases built before these models became tables still have views under those names."""
    load_fixture_csvs(db)
    build_identity(db)
    db.execute("create schema if not exists staging")
    db.execute("create schema if not exists intermediate")
    for schema, name in [("staging", "stg_fights"), ("staging", "stg_fight_round_stats"), ("intermediate", "int_fighter_fight")]:
        db.execute(f"create view {schema}.{name} as select 1 as stale")
    db.commit()

    assert dbt("build")
    db.rollback()
    kinds = dict(db.execute(
        "select table_name, table_type from information_schema.tables"
        " where table_name in ('stg_fights', 'stg_fight_round_stats', 'int_fighter_fight', 'stg_events')"
    ).fetchall())
    assert kinds == {
        "stg_fights": "BASE TABLE", "stg_fight_round_stats": "BASE TABLE",
        "int_fighter_fight": "BASE TABLE", "stg_events": "VIEW",
    }


def test_a_fighter_named_by_details_keeps_none_of_another_persons_attributes(db):
    from tests.identity.test_job import TYRELL, load_with_extras

    load_with_extras(
        db,
        bouts=[("Tyrell Fortune vs. Alan Alpha", "Heavyweight Bout")],
        tott=TYRELL,
        details=[("tf01", "Tyrell,Fortune,")],
    )
    build_identity(db)
    assert dbt("build", "--select", "staging", "--indirect-selection", "cautious")
    db.rollback()
    row = db.execute(
        "select fighter_name, height_in, weight_lbs, reach_in, stance, dob from staging.stg_fighters "
        "where fighter_id = 'tf01'"
    ).fetchone()
    assert row == ("Tyrell Fortune", None, None, None, None, None)
    # his fight is attributed to him, and an ordinary fighter keeps every attribute
    assert db.execute(
        "select method from staging.stg_fighter_identity where name_as_written = 'Tyrell Fortune'"
    ).fetchone() == ("details",)
    assert db.execute("select weight_lbs, reach_in from staging.stg_fighters where fighter_id = 'aa01'").fetchone() == (155, 72)
