"""The page's shared database connection: it must recover by itself and never leak connection details."""

from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from tests.conftest import TEST_DATABASE_URL

PAGE = Path(__file__).resolve().parents[2] / "app" / "streamlit_app.py"


@pytest.fixture(autouse=True)
def fresh_connection_cache():
    """The page's cached connection is process-wide: start and end every test without one."""
    st.cache_resource.clear()
    yield
    st.cache_resource.clear()


def _run_page():
    at = AppTest.from_file(str(PAGE), default_timeout=30)
    at.run()
    return at


def _page_backends(conn):
    conn.rollback()  # pg_stat_activity is a per-transaction snapshot
    rows = conn.execute(
        "select pid from pg_stat_activity where application_name = 'fighterprints-web'"
    ).fetchall()
    return [r[0] for r in rows]


def test_page_recovers_after_its_connection_is_killed(built_marts, monkeypatch):
    """Postgres restarts or an idle timeout kills the cached connection: the next load must just work."""
    monkeypatch.setenv("UFC_DATABASE_URL", TEST_DATABASE_URL)
    assert not _run_page().exception
    pids = _page_backends(built_marts)
    assert len(pids) == 1
    built_marts.execute("select pg_terminate_backend(%s)", (pids[0],))
    at = _run_page()
    assert not at.exception
    assert len(at.selectbox) == 2
    assert not at.error
    new = _page_backends(built_marts)
    assert len(new) == 1 and new != pids  # a new backend, not the dead one


def test_page_survives_a_connection_that_dies_between_check_and_query(built_marts, monkeypatch):
    """The cheap check passes, then the backend goes away before the real query: retry on a fresh connection."""
    from app import data

    monkeypatch.setenv("UFC_DATABASE_URL", TEST_DATABASE_URL)
    assert not _run_page().exception
    real = data.has_data
    killed = []

    def kill_then_query(conn):
        if not killed:
            killed.append(True)
            built_marts.execute("select pg_terminate_backend(%s)", (conn.info.backend_pid,))
        return real(conn)

    monkeypatch.setattr(data, "has_data", kill_then_query)
    at = _run_page()
    assert killed
    assert not at.exception
    assert len(at.selectbox) == 2


def test_page_shows_a_friendly_message_while_the_database_is_down_then_recovers(built_marts, monkeypatch):
    secret = "hunter2secret"
    monkeypatch.setenv("UFC_DATABASE_URL", f"postgresql://ufc:{secret}@127.0.0.1:1/ufc")
    down = _run_page()
    assert not down.exception
    assert len(down.selectbox) == 0
    assert any("database" in e.value.lower() for e in down.error)
    shown = " ".join([e.value for e in down.error] + [m.value for m in down.markdown])
    for leak in (secret, "127.0.0.1", "postgresql://", "refused", "ufc:"):
        assert leak not in shown

    monkeypatch.setenv("UFC_DATABASE_URL", TEST_DATABASE_URL)  # the failure must not have been cached
    up = _run_page()
    assert not up.exception
    assert len(up.selectbox) == 2
    assert not up.error


def test_cached_connection_is_rejected_when_closed_or_in_a_failed_transaction(built_marts, monkeypatch):
    import psycopg

    from app.conn import is_healthy

    monkeypatch.setenv("UFC_DATABASE_URL", TEST_DATABASE_URL)
    conn = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
    try:
        assert is_healthy(conn)
        conn.execute("begin")
        with pytest.raises(psycopg.errors.UndefinedTable):
            conn.execute("select * from no_such_table")
        assert not is_healthy(conn)  # left inside a failed transaction
        conn.rollback()
        assert is_healthy(conn)
    finally:
        conn.close()
    assert not is_healthy(conn)


def test_checking_a_connection_waits_for_a_query_another_session_is_running(monkeypatch):
    """Two sessions share one connection: the health check of one must not close it under the other's query."""
    import threading
    import time

    import psycopg

    from app.conn import _validate

    conn = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
    result = {}

    def slow_query():
        try:
            result["row"] = conn.execute("select pg_sleep(1), 7").fetchone()[1]
        except psycopg.Error as exc:
            result["error"] = repr(exc)

    thread = threading.Thread(target=slow_query)
    thread.start()
    time.sleep(0.3)  # the slow query is now in flight
    try:
        assert _validate(conn)
        thread.join()
        assert result == {"row": 7}
        assert not conn.closed
    finally:
        thread.join()
        conn.close()
