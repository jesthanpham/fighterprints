import psycopg
import pytest

from tests.helpers import fixture_bytes, load_fixture_csvs, snapshot
from ufc.config import FILES
from ufc.ingest.load import (
    SchemaDriftError,
    ShrinkGuardError,
    column_name,
    load_all,
    load_latest,
    validate_header,
)


def test_column_name_examples():
    assert column_name("SIG.STR.") == "sig_str"
    assert column_name("SIG.STR. %") == "sig_str_pct"
    assert column_name("TOTAL STR.") == "total_str"
    assert column_name("SUB.ATT") == "sub_att"
    assert column_name("REV.") == "rev"
    assert column_name("TIME FORMAT") == "time_format"
    assert column_name("TD %") == "td_pct"


def test_header_drift_lists_columns():
    with pytest.raises(SchemaDriftError) as err:
        validate_header("ufc_fighter_tott", ["FIGHTER", "HEIGHT", "WEIGHT", "REACH_IN", "STANCE", "DOB", "URL"])
    assert "REACH" in str(err.value)
    assert "REACH_IN" in str(err.value)


def test_correct_header_passes():
    validate_header("ufc_event_details", ["EVENT", "URL", "DATE", "LOCATION"])


def test_load_creates_text_table(db):
    snapshot(db, "ufc_fight_stats", fixture_bytes("ufc_fight_stats"))
    result = load_latest(db, "ufc_fight_stats")
    assert result.skipped is False
    assert result.row_count == 19
    columns = [r[0] for r in db.execute(
        "select column_name from information_schema.columns "
        "where table_schema = 'src' and table_name = 'ufc_fight_stats' order by ordinal_position"
    ).fetchall()]
    assert "sig_str_pct" in columns and "_snapshot_sha" in columns and "_row_num" in columns
    count = db.execute("select count(*) from src.ufc_fight_stats").fetchone()[0]
    assert count == 19
    # trailing spaces are kept: cleaning is dbt's job
    snapshot(db, "ufc_fight_results", fixture_bytes("ufc_fight_results"))
    load_latest(db, "ufc_fight_results")
    method = db.execute("select method from src.ufc_fight_results where _row_num = 1").fetchone()[0]
    assert method == "KO/TKO "


def test_unchanged_snapshot_is_skipped(db):
    snapshot(db, "ufc_event_details", fixture_bytes("ufc_event_details"))
    load_latest(db, "ufc_event_details")
    logs_before = db.execute("select count(*) from src.load_log").fetchone()[0]
    snapshot(db, "ufc_event_details", fixture_bytes("ufc_event_details"))  # same content re-fetched
    result = load_latest(db, "ufc_event_details")
    assert result.skipped is True
    assert db.execute("select count(*) from src.load_log").fetchone()[0] == logs_before


def test_shrink_guard_keeps_previous_table(db):
    full = fixture_bytes("ufc_fighter_tott")
    snapshot(db, "ufc_fighter_tott", full)
    load_latest(db, "ufc_fighter_tott")
    truncated = b"\n".join(full.splitlines()[:5]) + b"\n"  # header + 4 of 7 rows
    snapshot(db, "ufc_fighter_tott", truncated)
    with pytest.raises(ShrinkGuardError):
        load_latest(db, "ufc_fighter_tott")
    assert db.execute("select count(*) from src.ufc_fighter_tott").fetchone()[0] == 7


def test_revert_to_previous_version_loads_it(db):
    full = fixture_bytes("ufc_fight_details")
    snapshot(db, "ufc_fight_details", full)
    load_latest(db, "ufc_fight_details")
    changed = full.replace(b"Alan Alpha vs. Ben Beta", b"Alan Alpha vs. Benjamin Beta")  # an upstream edit
    snapshot(db, "ufc_fight_details", changed)
    assert load_latest(db, "ufc_fight_details").skipped is False
    snapshot(db, "ufc_fight_details", full)  # upstream reverts
    result = load_latest(db, "ufc_fight_details")
    assert result.skipped is False
    assert result.row_count == 5


def test_drifted_header_does_not_load(db):
    bad = b"EVENT,LINK,DATE,LOCATION\nUFC 1,x,y,z\n"
    snapshot(db, "ufc_event_details", fixture_bytes("ufc_event_details"))
    load_latest(db, "ufc_event_details")
    snapshot(db, "ufc_event_details", bad)
    with pytest.raises(SchemaDriftError):
        load_latest(db, "ufc_event_details")
    assert db.execute("select count(*) from src.ufc_event_details").fetchone()[0] == 2


def test_load_that_fails_midway_keeps_previous_rows(db):
    full = fixture_bytes("ufc_event_details")
    snapshot(db, "ufc_event_details", full)
    load_latest(db, "ufc_event_details")
    # passes the header and shrink checks, but Postgres text can't hold a NUL byte, so the copy itself fails
    snapshot(db, "ufc_event_details", full.rstrip() + b"\nUFC\x00301,x,y,z\n")
    with pytest.raises(psycopg.DataError):
        load_latest(db, "ufc_event_details")
    assert db.execute("select count(*) from src.ufc_event_details").fetchone()[0] == 2


def table_state(db):
    """Every src table's rows (in order) and the load log: what an all-or-nothing load must leave alone."""
    tables = {name: db.execute(f"select * from src.{name} order by _row_num").fetchall() for name in FILES}
    log = db.execute("select file_name, sha256, row_count from src.load_log order by id").fetchall()
    return tables, log


def new_versions_of_the_first_three_files(db):
    """A newer upstream version of files 1-3 (same size, changed text), snapshotted but not loaded."""
    for name, old, new in (
        ("ufc_event_details", b"Las Vegas", b"Paris"),
        ("ufc_fight_details", b"Alan Alpha vs. Ben Beta", b"Alan Alpha vs. Benjamin Beta"),
        ("ufc_fight_results", b"Herb Dean", b"Mike Beltran"),
    ):
        content = fixture_bytes(name)
        assert old in content, name
        snapshot(db, name, content.replace(old, new))


def test_load_all_loads_every_file_once(db):
    for name in FILES:
        snapshot(db, name, fixture_bytes(name))
    results = load_all(db, FILES)
    assert [r.file_name for r in results] == list(FILES)
    assert not any(r.skipped for r in results)
    assert db.execute("select count(*) from src.load_log").fetchone()[0] == len(FILES)
    assert all(r.skipped for r in load_all(db, FILES))


def test_shrink_on_a_later_file_leaves_every_table_as_it_was(db):
    load_fixture_csvs(db)
    before = table_state(db)
    new_versions_of_the_first_three_files(db)
    stats = fixture_bytes("ufc_fight_stats")
    snapshot(db, "ufc_fight_stats", b"\n".join(stats.splitlines()[:6]) + b"\n")  # file 4 shrinks
    with pytest.raises(ShrinkGuardError):
        load_all(db, FILES)
    assert table_state(db) == before


def test_schema_drift_on_the_last_file_leaves_every_table_as_it_was(db):
    load_fixture_csvs(db)
    before = table_state(db)
    new_versions_of_the_first_three_files(db)
    snapshot(db, "ufc_fighter_tott", b"FIGHTER,HEIGHT,WEIGHT,REACH_IN,STANCE,DOB,URL\nx,x,x,x,x,x,x\n")
    with pytest.raises(SchemaDriftError):
        load_all(db, FILES)
    assert table_state(db) == before


def test_a_failed_copy_on_a_later_file_rolls_back_the_earlier_files(db):
    load_fixture_csvs(db)
    before = table_state(db)
    new_versions_of_the_first_three_files(db)
    # passes every check, but Postgres text can't hold a NUL byte, so the copy itself fails
    snapshot(db, "ufc_fight_stats", fixture_bytes("ufc_fight_stats").rstrip() + b"\nUFC\x00,x,1,x" + b",x" * 15 + b"\n")
    with pytest.raises(psycopg.DataError):
        load_all(db, FILES)
    assert table_state(db) == before


def test_when_every_file_is_valid_all_of_them_move_together(db):
    load_fixture_csvs(db)
    new_versions_of_the_first_three_files(db)
    results = load_all(db, FILES)
    assert [r.skipped for r in results] == [False, False, False, True, True, True]
    assert db.execute("select referee from src.ufc_fight_results where _row_num = 1").fetchone()[0] == "Mike Beltran"
