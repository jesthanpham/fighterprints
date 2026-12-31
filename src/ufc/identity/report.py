"""Identity-resolution numbers quoted in the README: python -m ufc.cli report."""

import psycopg

HOW_ORDER = ("exact", "exact_weight", "exact_age", "exact_nearest_weight", "alias", "normalized", "fuzzy", "details", "published", "unresolved")


def identity_report(conn: psycopg.Connection) -> dict:
    counts = dict(conn.execute("select method, count(*) from src.fighter_identity group by 1").fetchall())
    total = sum(counts.values())
    exact = counts.get("exact", 0)
    unresolved = counts.get("unresolved", 0)
    not_exact = total - exact  # needed more than a plain name match
    latest = conn.execute("select max(event_date) from staging.stg_events").fetchone()[0]
    return {
        "as_of": latest,
        "appearances": total,
        "by_method": {m: counts.get(m, 0) for m in HOW_ORDER},
        "exact_share": exact / total if total else 0.0,
        "resolved_share": (total - unresolved) / total if total else 0.0,
        "not_exact": not_exact,
        "rescued_by_fallback": not_exact - unresolved,
    }


def format_report(r: dict) -> str:
    lines = [f"data through {r['as_of']}", f"appearances: {r['appearances']:,}"]
    lines += [f"  {m}: {n:,}" for m, n in r["by_method"].items()]
    lines += [
        f"matched by exact name: {r['exact_share']:.2%}",
        f"resolved overall: {r['resolved_share']:.2%}",
        f"fallback rescued {r['rescued_by_fallback']} of {r['not_exact']} non-exact appearances",
    ]
    return "\n".join(lines)
