"""Build src.fighter_identity from the loaded src tables."""

import csv
from collections import Counter
from dataclasses import replace
from datetime import date, datetime
from importlib.resources import files

import psycopg

from ufc.identity.resolve import Appearance, DetailsRecord, FighterRecord, Resolution, names_agree, resolve

MISSING = {"", "--", "---"}


def _id_from_url(url: str) -> str:
    return url.strip().rstrip("/").rsplit("/", 1)[-1]


def _date(text: str | None, fmt: str) -> date | None:
    text = (text or "").strip()
    if text in MISSING:
        return None
    try:
        return datetime.strptime(text, fmt).date()
    except ValueError:
        return None


def _lbs(text: str | None) -> int | None:
    digits = "".join(ch for ch in (text or "") if ch.isdigit())
    return int(digits) if digits else None


def load_aliases() -> dict[str, str]:
    text = files("ufc.identity").joinpath("aliases.csv").read_text()
    return {row["name_as_written"].strip(): row["fighter_id"].strip() for row in csv.DictReader(text.splitlines())}


def name_conflicts(
    results: list[Resolution], fighters: list[FighterRecord], details: list[DetailsRecord]
) -> dict[str, str]:
    """{fighter_id: details name} for ids the heights file names as someone else.

    Only ids that appearances were resolved to by their details name are checked, and not when the fights
    file already backs the heights file's name (an exact, alias, normalized or fuzzy match to that id):
    then the heights row is the person the fights name, and nothing needs correcting.
    """
    by_details = {r.fighter_id for r in results if r.method == "details"}
    confirmed = {r.fighter_id for r in results if r.method not in ("details", "published", "unresolved")}
    heights_name = {f.fighter_id: f.name for f in fighters}
    return {
        d.fighter_id: d.name
        for d in details
        if d.fighter_id in by_details - confirmed and not names_agree(heights_name[d.fighter_id], d.name)
    }


def published_fighters(conn: psycopg.Connection) -> dict[tuple[str, str], str]:
    """{(fight_id, opponent's name): fighter_id} for every fight on the live site; empty before the first publish.

    The timeline names only the opponent, so that is how a side of a fight is looked up. The live marts are
    replaced only by a build that passed every check, so a failed run never changes what this returns.
    """
    if conn.execute("select to_regclass('marts.fighter_fight_timeline')").fetchone()[0] is None:
        return {}
    rows = conn.execute("select fight_id, opponent_name, fighter_id from marts.fighter_fight_timeline").fetchall()
    return {(fight_id, opponent): fighter_id for fight_id, opponent, fighter_id in rows}


def keep_published(
    results: list[Resolution], opponents: dict[tuple[str, str], str], published: dict[tuple[str, str], str],
    known_ids: set[str],
) -> list[Resolution]:
    """A fight already on the site keeps its fighter, as long as the source still lists that fighter.

    Without this, a newcomer who shares a name would make the other fighter's old fights ambiguous, or take them.
    """
    out = []
    for r in results:
        before = published.get((r.fight_id, opponents.get((r.fight_id, r.name_as_written))))
        if before in known_ids and before != r.fighter_id:
            r = replace(r, fighter_id=before, method="published")
        out.append(r)
    return out


def build_identity(conn: psycopg.Connection) -> dict[str, int]:
    event_dates = {
        name.strip(): _date(when, "%B %d, %Y")
        for name, when in conn.execute("select event, date from src.ufc_event_details").fetchall()
    }
    appearances, seen, opponents = [], set(), {}
    for event, bout, weight_class, url in conn.execute(
        "select event, bout, weightclass, url from src.ufc_fight_results order by _row_num"
    ).fetchall():
        fight_id = _id_from_url(url)
        if fight_id in seen:
            continue
        seen.add(fight_id)
        names = [name.strip() for name in bout.split(" vs. ")]
        for name in names:
            appearances.append(Appearance(fight_id, name, weight_class.strip(), event_dates.get(event.strip())))
        if len(names) == 2:
            opponents[fight_id, names[0]], opponents[fight_id, names[1]] = names[1], names[0]

    by_id: dict[str, FighterRecord] = {}
    for name, weight, dob, url in conn.execute(
        "select fighter, weight, dob, url from src.ufc_fighter_tott order by _row_num"
    ).fetchall():
        fighter_id = _id_from_url(url)
        # a fighter listed twice is still one candidate: the first row counts, as in stg_fighters
        by_id.setdefault(fighter_id, FighterRecord(fighter_id, name.strip(), _lbs(weight), _date(dob, "%b %d, %Y")))
    fighters = list(by_id.values())
    details = [
        DetailsRecord(_id_from_url(url), " ".join(f"{first or ''} {last or ''}".split()))
        for first, last, url in conn.execute("select first, last, url from src.ufc_fighter_details order by _row_num").fetchall()
    ]
    results = resolve(appearances, fighters, load_aliases(), details)
    results = keep_published(results, opponents, published_fighters(conn), set(by_id))
    conflicts = name_conflicts(results, fighters, details)

    try:
        conn.execute("delete from src.fighter_identity")
        with conn.cursor().copy(
            "copy src.fighter_identity (fight_id, name_as_written, fighter_id, method) from stdin"
        ) as copy:
            for r in {(r.fight_id, r.name_as_written): r for r in results}.values():
                copy.write_row([r.fight_id, r.name_as_written, r.fighter_id, r.method])
        conn.execute("delete from src.fighter_name_conflict")
        with conn.cursor().copy("copy src.fighter_name_conflict (fighter_id, details_name) from stdin") as copy:
            for row in sorted(conflicts.items()):
                copy.write_row(row)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return dict(Counter(r.method for r in results))
