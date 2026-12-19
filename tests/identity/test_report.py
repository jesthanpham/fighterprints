from datetime import date

from ufc.identity.report import format_report, identity_report


def test_report_counts_methods_and_fallback(db):
    db.execute("create schema if not exists staging")
    db.execute("create table if not exists staging.stg_events (event_date date)")
    db.execute("insert into staging.stg_events values ('2026-12-12')")
    rows = [("f1", "a", "x", "exact"), ("f2", "b", "y", "exact"), ("f3", "c", "z", "alias"), ("f4", "d", None, "unresolved")]
    for r in rows:
        db.execute("insert into src.fighter_identity values (%s,%s,%s,%s)", r)
    rep = identity_report(db)
    assert rep["appearances"] == 4
    assert rep["not_exact"] == 2
    assert rep["rescued_by_fallback"] == 1
    assert rep["by_method"]["details"] == 0
    assert rep["as_of"] == date(2026, 12, 12)
    assert "fallback rescued 1 of 2" in format_report(rep)
