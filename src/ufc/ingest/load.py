"""Load the latest snapshot of each file into src.<file>, behind a header contract and a shrink guard."""

import csv
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass

import psycopg
from psycopg import sql

from ufc.config import EXPECTED_COLUMNS

SHRINK_LIMIT = 0.90  # refuse a load with fewer than 90% of the previous load's rows


class SchemaDriftError(Exception):
    """The upstream header no longer matches the contract."""


class ShrinkGuardError(Exception):
    """The upstream file lost too many rows; likely truncated or broken."""


@dataclass(frozen=True)
class LoadResult:
    file_name: str
    sha256: str
    row_count: int
    previous_row_count: int | None
    skipped: bool


def column_name(header: str) -> str:
    name = header.lower().replace("%", "pct")
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")


def validate_header(name: str, header: list[str]) -> None:
    expected = EXPECTED_COLUMNS[name]
    if header != expected:
        missing = [c for c in expected if c not in header]
        unexpected = [c for c in header if c not in expected]
        raise SchemaDriftError(
            f"{name}: header changed. missing={missing} unexpected={unexpected} "
            f"(expected {expected}, got {header})"
        )


def _parse(content: bytes) -> tuple[list[str], list[list[str]]]:
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    if not rows:
        return [], []
    return rows[0], rows[1:]


@dataclass(frozen=True)
class _Pending:
    """A file that passed every check and is ready to be written."""

    name: str
    sha256: str
    header: list[str]
    rows: list[list[str]]
    previous_row_count: int | None


def _prepare(conn: psycopg.Connection, name: str) -> LoadResult | _Pending:
    """Read the file's latest snapshot and run every check. Writes nothing: a LoadResult means unchanged."""
    snap = conn.execute(
        """
        select sha256, content from raw.file_snapshots
        where file_name = %s order by last_seen_at desc, snapshot_id desc limit 1
        """,
        (name,),
    ).fetchone()
    if snap is None:
        raise LookupError(f"no snapshot for {name}")
    sha, content = snap
    last = conn.execute(
        "select sha256, row_count from src.load_log where file_name = %s order by id desc limit 1", (name,)
    ).fetchone()
    previous_rows = last[1] if last else None
    if last and last[0] == sha:
        return LoadResult(name, sha, last[1], last[1], skipped=True)

    header, rows = _parse(bytes(content))
    validate_header(name, header)
    for i, row in enumerate(rows, start=1):
        if len(row) != len(header):
            raise SchemaDriftError(f"{name}: row {i} has {len(row)} fields, expected {len(header)}")
    if previous_rows and len(rows) < SHRINK_LIMIT * previous_rows:
        raise ShrinkGuardError(
            f"{name}: {len(rows)} rows vs {previous_rows} last time (below {SHRINK_LIMIT:.0%}); not loading"
        )
    return _Pending(name, sha, header, rows, previous_rows)


def _write(conn: psycopg.Connection, file: _Pending) -> LoadResult:
    """Refill src.<file> and log it, inside the caller's transaction (no commit here)."""
    table = sql.Identifier("src", file.name)
    columns = [column_name(h) for h in file.header] + ["_row_num", "_snapshot_sha"]
    # Refill the table in place: dbt's staging views read from it, so Postgres refuses to drop it.
    conn.execute(
        sql.SQL("create table if not exists {} ({})").format(
            table,
            sql.SQL(", ").join(
                sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL("int" if c == "_row_num" else "text"))
                for c in columns
            ),
        )
    )
    conn.execute(sql.SQL("truncate {}").format(table))
    with conn.cursor().copy(
        sql.SQL("copy {} ({}) from stdin").format(table, sql.SQL(", ").join(map(sql.Identifier, columns)))
    ) as copy:
        for i, row in enumerate(file.rows, start=1):
            copy.write_row([*row, i, file.sha256])
    conn.execute(
        "insert into src.load_log (file_name, sha256, row_count, previous_row_count) values (%s, %s, %s, %s)",
        (file.name, file.sha256, len(file.rows), file.previous_row_count),
    )
    return LoadResult(file.name, file.sha256, len(file.rows), file.previous_row_count, skipped=False)


def load_all(conn: psycopg.Connection, names: Sequence[str]) -> list[LoadResult]:
    """Load the latest snapshot of every file, all or nothing.

    Every file is checked first (header, row widths, shrink guard); only if all pass are they written, in one
    transaction. A failure in any file, at the checks or while writing, leaves every src table and the load
    log exactly as they were, so the tables never mix versions of the upstream repo.
    """
    try:
        prepared = [_prepare(conn, name) for name in names]
        results = [p if isinstance(p, LoadResult) else _write(conn, p) for p in prepared]
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return results


def load_latest(conn: psycopg.Connection, name: str) -> LoadResult:
    """Load one file's latest snapshot (see load_all)."""
    return load_all(conn, [name])[0]
