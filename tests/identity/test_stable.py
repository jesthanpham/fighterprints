"""New upstream rows must not break the fights that are already on the site."""

import pytest

from tests.helpers import build_marts, fixture_bytes, load_fixture_csvs, snapshot
from ufc.identity.job import build_identity
from ufc.ingest.load import load_latest
from ufc.publish import BuildFailed

URL = "http://ufcstats.com/"
ALAN = 'Alan Alpha,"5\' 10""",155 lbs.,"72""",Orthodox,"Jan 01, 1995",' + URL + "fighter-details/"


def reload(db, name: str, content: bytes) -> None:
    snapshot(db, name, content)
    load_latest(db, name)


def add_rows(db, name: str, *rows: str) -> None:
    reload(db, name, fixture_bytes(name) + ("\n".join(rows) + "\n").encode())


def alans_fights(db) -> dict:
    return {fight: (fighter, method) for fight, fighter, method in db.execute(
        "select fight_id, fighter_id, method from src.fighter_identity where name_as_written = 'Alan Alpha'")}


@pytest.fixture
def published(db):
    load_fixture_csvs(db)
    build_identity(db)
    build_marts(db)
    db.rollback()
    return db


def test_a_repeated_fighter_row_does_not_make_the_fighter_ambiguous(db):
    load_fixture_csvs(db)
    # the same fighter again, listed at another weight: the first row counts, as in stg_fighters
    add_rows(db, "ufc_fighter_tott", ALAN.replace("155 lbs.", "205 lbs.") + "aa01")
    build_identity(db)
    assert alans_fights(db) == {"f1": ("aa01", "exact"), "f4": ("aa01", "exact")}


def test_a_new_fighter_of_the_same_name_leaves_published_fights_alone(published):
    before = published.execute("select * from marts.fighter_print_params order by fighter_id").fetchall()
    add_rows(published, "ufc_fighter_tott", ALAN + "new1")
    for _ in range(2):  # and it stays that way on the runs after
        build_identity(published)
        assert alans_fights(published) == {"f1": ("aa01", "published"), "f4": ("aa01", "published")}
        build_marts(published)
        published.rollback()
        assert published.execute("select * from marts.fighter_print_params order by fighter_id").fetchall() == before


def test_a_published_fight_is_not_moved_to_another_fighter(published):
    # the lister now has Alan at 205, and a newcomer of his name at 155: weight alone would pick the newcomer
    tott = fixture_bytes("ufc_fighter_tott").replace(b'Alan Alpha,"5\' 10""",155', b'Alan Alpha,"5\' 10""",205')
    reload(published, "ufc_fighter_tott", tott + (ALAN + "new1\n").encode())
    build_identity(published)
    assert alans_fights(published) == {"f1": ("aa01", "published"), "f4": ("aa01", "published")}


def test_a_new_fight_between_two_same_name_fighters_is_still_not_guessed(published):
    add_rows(published, "ufc_fighter_tott", ALAN + "new1")
    add_rows(published, "ufc_fight_results",
             f"UFC 300: Alpha vs. Beta ,Alan Alpha vs. Ben Beta,W/L,Lightweight Bout,KO/TKO ,1,1:00,3 Rnd (5-5-5),Ref,x,{URL}fight-details/f9")
    build_identity(published)
    assert alans_fights(published)["f9"] == (None, "unresolved")


def test_a_published_fighter_who_left_the_source_is_matched_afresh(published):
    reload(published, "ufc_fighter_tott", fixture_bytes("ufc_fighter_tott").replace(b"fighter-details/aa01", b"fighter-details/aa02"))
    build_identity(published)
    assert alans_fights(published) == {"f1": ("aa02", "exact"), "f4": ("aa02", "exact")}


@pytest.mark.parametrize("blank", [b"", b"   "])
@pytest.mark.parametrize(("name", "url"), [
    ("ufc_fight_results", b"http://ufcstats.com/fight-details/f1"),
    ("ufc_fighter_tott", b"http://ufcstats.com/fighter-details/aa01"),
])
def test_a_blank_url_blocks_publishing(published, name, url, blank):
    before = published.execute("select * from marts.fighter_print_params order by fighter_id").fetchall()
    content = fixture_bytes(name)
    assert url in content
    reload(published, name, content.replace(url, blank))
    build_identity(published)
    with pytest.raises(BuildFailed):
        build_marts(published)
    published.rollback()
    assert published.execute("select * from marts.fighter_print_params order by fighter_id").fetchall() == before
