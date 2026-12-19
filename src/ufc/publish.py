"""Write-audit-publish for the marts.

dbt builds and tests the marts in `marts_staging`. Only when the whole build passed does `publish_marts` move
them into the live `marts` schema, all in one transaction: a reader sees the old set or the new set, never a
missing or half-updated one. If a test fails, nothing is published and the live marts stay as they were.
"""

import json
import logging
import random
import time
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg import sql

LIVE = "marts"
STAGING = "marts_staging"
OLD = "marts_old"  # the replaced tables, only between the publish commit and their removal
RELKINDS = ("r", "p", "v", "m", "f")  # table, partitioned table, view, materialized view, foreign table

log = logging.getLogger(__name__)


class PublishError(RuntimeError):
    pass


class BuildFailed(RuntimeError):
    pass


@contextmanager
def build_lock(conn: psycopg.Connection):
    """One build at a time. A second run would drop the staging tables the first is building, or publish them
    before their tests ran. The lock belongs to the session, so it outlives the commits inside and is released
    if the process dies."""
    conn.rollback()
    if not conn.execute("select pg_try_advisory_lock(hashtext('ufc.publish'))").fetchone()[0]:
        conn.rollback()
        raise PublishError("another build is running; this one did not touch anything")
    conn.commit()
    try:
        yield
    finally:
        conn.rollback()
        conn.execute("select pg_advisory_unlock(hashtext('ufc.publish'))")
        conn.commit()


def mart_names(manifest_path: Path) -> list[str]:
    """The marts the dbt project defines, read from its manifest."""
    nodes = json.loads(Path(manifest_path).read_text())["nodes"].values()
    return sorted(n["name"] for n in nodes if n["resource_type"] == "model" and n["schema"] == STAGING)


def reset_staging(conn: psycopg.Connection, lock_timeout_ms: int = 5000) -> None:
    """Remove what a crashed run left behind and start from an empty staging schema."""
    conn.rollback()
    conn.execute(sql.SQL("set local lock_timeout = {}").format(sql.Literal(lock_timeout_ms)))
    for schema in (STAGING, OLD):
        conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("create schema {}").format(sql.Identifier(STAGING)))
    conn.commit()


def _relations(conn, schema: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "select c.relname from pg_class c where c.relnamespace = to_regnamespace(%s) and c.relkind = any(%s) "
        "order by 1", (schema, list(RELKINDS)))]


def _grants(conn, schema: str) -> dict[str, list[tuple[str, str, bool]]]:
    """(grantee, privilege, grantable) per relation in the schema, from each relation's own ACL."""
    out: dict[str, list] = {}
    for name, grantee, privilege, grantable in conn.execute(
        "select c.relname, a.grantee::regrole::text, a.privilege_type, a.is_grantable "
        "from pg_class c cross join lateral aclexplode(c.relacl) a "
        "where c.relnamespace = to_regnamespace(%s) and c.relkind = any(%s) and a.grantee <> c.relowner",
        (schema, list(RELKINDS)),
    ):
        out.setdefault(name, []).append((grantee, privilege, grantable))
    return out


def _default_grants(conn) -> list[tuple[str, str, bool]]:
    """What `alter default privileges ... in schema marts grant ... on tables` would have given a new table."""
    return [tuple(r) for r in conn.execute(
        "select a.grantee::regrole::text, a.privilege_type, a.is_grantable "
        "from pg_default_acl d cross join lateral aclexplode(d.defaclacl) a "
        "where d.defaclnamespace = to_regnamespace(%s) and d.defaclobjtype = 'r' and d.defaclrole = current_user::regrole "
        "and a.grantee <> d.defaclrole", (LIVE,))]


def _dependents(conn) -> list[str]:
    """Views elsewhere that read a live mart. They would keep following the old table after the swap."""
    return [r[0] for r in conn.execute(
        "select distinct dn.nspname || '.' || dc.relname from pg_depend d "
        "join pg_rewrite rw on rw.oid = d.objid join pg_class dc on dc.oid = rw.ev_class "
        "join pg_namespace dn on dn.oid = dc.relnamespace join pg_class sc on sc.oid = d.refobjid "
        "where d.classid = 'pg_rewrite'::regclass and d.refclassid = 'pg_class'::regclass "
        "and sc.relnamespace = to_regnamespace(%s) and dc.oid <> sc.oid and dn.nspname <> %s", (LIVE, LIVE))]


def _grant(conn, schema: str, table: str, grants: Iterable[tuple[str, str, bool]]) -> None:
    for grantee, privilege, grantable in grants:
        who = sql.SQL("public") if grantee in ("-", "") else sql.Identifier(grantee)
        conn.execute(sql.SQL("grant {} on {}.{} to {}{}").format(
            sql.SQL(privilege), sql.Identifier(schema), sql.Identifier(table), who,
            sql.SQL(" with grant option") if grantable else sql.SQL("")))


def _publish_once(conn: psycopg.Connection, expected: list[str], lock_timeout_ms: int, wait: bool) -> None:
    conn.rollback()
    conn.execute(sql.SQL("set local lock_timeout = {}").format(sql.Literal(lock_timeout_ms)))
    staged = set(_relations(conn, STAGING))
    missing = sorted(set(expected) - staged)
    if missing:
        raise PublishError(f"not publishing: {STAGING} has no {', '.join(missing)}")
    conn.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(LIVE)))
    if dependents := _dependents(conn):
        raise PublishError(f"not publishing: {', '.join(dependents)} read the live marts and would keep the old tables")
    conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(OLD)))
    conn.execute(sql.SQL("create schema {}").format(sql.Identifier(OLD)))
    live, old_grants, defaults = _relations(conn, LIVE), _grants(conn, LIVE), _default_grants(conn)
    if live:  # all the live marts to ourselves, before changing anything
        conn.execute(sql.SQL("lock table {} in access exclusive mode{}").format(
            sql.SQL(", ").join(sql.Identifier(LIVE, n) for n in live), sql.SQL("" if wait else " nowait")))
    for name in live:  # sets the tables of this run apart; a mart no longer in the project ends up here too
        conn.execute(sql.SQL("alter table {}.{} set schema {}").format(
            sql.Identifier(LIVE), sql.Identifier(name), sql.Identifier(OLD)))
    for name in expected:
        conn.execute(sql.SQL("alter table {}.{} set schema {}").format(
            sql.Identifier(STAGING), sql.Identifier(name), sql.Identifier(LIVE)))
        # a moved table keeps the privileges it was created with, so give it the replaced table's (or the schema default's)
        _grant(conn, LIVE, name, old_grants.get(name, defaults) if name in live else defaults)
    conn.commit()


def publish_marts(conn: psycopg.Connection, expected: Iterable[str], attempts: int = 15,
                  lock_timeout_ms: int = 3000, nowait_attempts: int = 10) -> None:
    """Make the tables in marts_staging the live marts, in one transaction.

    The swap needs every live mart to itself for a moment, and a reader's query may be holding one. The first
    `nowait_attempts` tries do not wait for it: they roll back untouched and retry after a short random pause, so
    a reader is never queued behind this and two sessions can never wait on each other. If the marts are still
    never free (a constantly busy site), the remaining tries wait up to `lock_timeout_ms` in the lock queue, which
    guarantees progress. A failed attempt changes nothing.
    """
    expected = sorted(expected)
    if not expected:
        raise PublishError("not publishing: the dbt project defines no marts")
    for attempt in range(1, attempts + 1):
        try:
            _publish_once(conn, expected, lock_timeout_ms, wait=attempt > nowait_attempts)
            break
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
            conn.rollback()
            if attempt == attempts:
                raise PublishError(f"the live marts stayed busy for {attempts} tries, so they were not changed") from None
            log.info("live marts busy (attempt %s of %s); retrying", attempt, attempts)
            time.sleep(random.uniform(0.05, 0.25) if attempt < nowait_attempts else 0.5)
        except BaseException:
            conn.rollback()
            raise
    try:  # the replaced tables are garbage now; if a reader still holds one, the next run removes it
        conn.execute(sql.SQL("set local lock_timeout = {}").format(sql.Literal(lock_timeout_ms)))
        for schema in (OLD, STAGING):
            conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(schema)))
        conn.commit()
    except psycopg.errors.LockNotAvailable:
        conn.rollback()
        log.warning("left %s in place; the next run removes it", OLD)


def build_and_publish(conn: psycopg.Connection, project_dir: Path, dbt_args: Iterable[str] = ()) -> None:
    """Clean up after any crashed run, `dbt build` everything, and publish the marts if the build passed.

    A failed build (any error-severity test, or a model that did not build) raises BuildFailed and leaves the live
    marts as they were. Warn-severity test failures do not fail the build.
    """
    with build_lock(conn):
        _build_and_publish(conn, project_dir, dbt_args)


def _build_and_publish(conn: psycopg.Connection, project_dir: Path, dbt_args: Iterable[str]) -> None:
    from dbt.cli.main import dbtRunner

    reset_staging(conn)
    args = ["build", *dbt_args, "--project-dir", str(project_dir), "--profiles-dir", str(project_dir)]
    if not dbtRunner().invoke(args).success:
        raise BuildFailed("dbt build failed: the live marts were not changed")
    publish_marts(conn, mart_names(Path(project_dir) / "target" / "manifest.json"))
