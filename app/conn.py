"""The page's shared database connection: cached, re-checked on every page load, replaced when it has died."""

import logging

import psycopg
import streamlit as st
from psycopg.pq import TransactionStatus

from ufc.config import database_url

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_SECONDS = 5
APPLICATION_NAME = "fighterprints-web"


class DatabaseUnavailable(Exception):
    """The database could not be reached. Carries no connection details, so it is safe to show."""


def is_healthy(conn: psycopg.Connection) -> bool:
    """A cheap check that the cached connection is open, idle (not inside a failed transaction) and answering."""
    try:
        # The connection is shared between sessions. Its status reads ACTIVE while another session's query is
        # running, so take the connection's lock first: that waits for the query instead of mistaking it for damage.
        with conn.lock:
            if conn.closed or conn.info.transaction_status != TransactionStatus.IDLE:
                return False
        conn.execute("select 1")  # autocommit: leaves the connection idle
        return True
    except psycopg.Error:
        return False


def _validate(conn: psycopg.Connection) -> bool:
    if is_healthy(conn):
        return True
    try:
        conn.close()
    except psycopg.Error:
        pass
    return False


@st.cache_resource(validate=_validate)
def get_conn() -> psycopg.Connection:
    # Failures are not cached by Streamlit: the next page load tries again.
    return psycopg.connect(
        database_url(),
        autocommit=True,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        application_name=APPLICATION_NAME,
    )


def query(fn, *args):
    """fn(conn, *args) on the shared connection. If the connection dies after the health check (or can't be
    made), drop it and try once more on a fresh one; if that fails too, raise DatabaseUnavailable."""
    for attempt in (1, 2):
        try:
            return fn(get_conn(), *args)
        except (psycopg.OperationalError, psycopg.InterfaceError) as exc:
            log.warning("database call failed (attempt %d): %s", attempt, exc)
            get_conn.clear()
    raise DatabaseUnavailable
