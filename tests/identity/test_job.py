from tests.conftest import reset
from tests.helpers import fixture_bytes, load_fixture_csvs, snapshot
from ufc.identity.job import build_identity
from ufc.ingest.load import load_latest


def test_build_identity_on_fixtures(db):
    load_fixture_csvs(db)
    counts = build_identity(db)
    assert counts.get("unresolved", 0) == 0
    rows = {
        (fight, name): fighter
        for fight, name, fighter in db.execute(
            "select fight_id, name_as_written, fighter_id from src.fighter_identity"
        ).fetchall()
    }
    assert rows[("f2", "Bruno Silva")] == "294aa73dbf37d281"
    assert rows[("f3", "Bruno Silva")] == "12ebd7d157e91701"
    assert rows[("f2", "Rafael Cerquiera")] == "rc01"
    # f4 is listed under two event names upstream, but appears once per fighter here
    assert sorted(k for k in rows if k[0] == "f4") == [("f4", "Alan Alpha"), ("f4", "Dan Delta")]
    assert len(rows) == 8  # 4 fights x 2 fighters


def test_build_identity_is_repeatable(db):
    load_fixture_csvs(db)
    first = build_identity(db)
    second = build_identity(db)
    assert first == second
    assert db.execute("select count(*) from src.fighter_identity").fetchone()[0] == 8


EVENT = "UFC 300: Alpha vs. Beta "
URL = "http://ufcstats.com/"


def load_with_extras(db, bouts=(), tott=(), details=()):
    """The fixtures plus extra bouts (bout, weight class), heights rows and details rows, as CSV text."""
    load_fixture_csvs(db)
    extra = {
        "ufc_fight_results": [
            f"{EVENT},{bout},W/L,{weight_class},KO/TKO ,1,1:00,3 Rnd (5-5-5),Ref,x,{URL}fight-details/x{i}"
            for i, (bout, weight_class) in enumerate(bouts)
        ],
        "ufc_fighter_tott": [f"{row},{URL}fighter-details/{fid}" for fid, row in tott],
        "ufc_fighter_details": [f"{row},{URL}fighter-details/{fid}" for fid, row in details],
    }
    for name, lines in extra.items():
        snapshot(db, name, fixture_bytes(name) + ("\n".join(lines) + "\n").encode())
        load_latest(db, name)


TYRELL = [("tf01", 'Regina Malpica,"5\' 5""",125 lbs.,"65""",Orthodox,"Oct 19, 2004"')]
ADRIAN = [("al01", 'Juan Adrian Luna,"5\' 6""",135 lbs.,--,,"Aug 20, 1995"')]


def test_details_names_resolve_fighters_the_heights_file_names_differently(db):
    load_with_extras(
        db,
        bouts=[("Tyrell Fortune vs. Alan Alpha", "Heavyweight Bout"),
               ("Adrian Luna Martinetti vs. Ben Beta", "Bantamweight Bout")],
        tott=TYRELL + ADRIAN,
        details=[("tf01", "Tyrell,Fortune,"), ("al01", "Adrian,Luna Martinetti,")],
    )
    counts = build_identity(db)
    assert counts["details"] == 2 and counts.get("unresolved", 0) == 0
    resolved = dict(db.execute(
        "select name_as_written, fighter_id from src.fighter_identity where method = 'details'"
    ).fetchall())
    assert resolved == {"Tyrell Fortune": "tf01", "Adrian Luna Martinetti": "al01"}


def test_only_clearly_different_people_are_recorded_as_name_conflicts(db):
    load_with_extras(
        db,
        bouts=[("Tyrell Fortune vs. Alan Alpha", "Heavyweight Bout"),
               ("Adrian Luna Martinetti vs. Ben Beta", "Bantamweight Bout")],
        tott=TYRELL + ADRIAN,
        details=[("tf01", "Tyrell,Fortune,"), ("al01", "Adrian,Luna Martinetti,")],
    )
    build_identity(db)
    # Adrian is Juan Adrian Luna with a shorter name; Tyrell Fortune is not Regina Malpica
    assert db.execute("select fighter_id, details_name from src.fighter_name_conflict").fetchall() == [
        ("tf01", "Tyrell Fortune")
    ]


def test_a_heights_name_the_fights_file_confirms_is_never_a_conflict(db):
    # "Regina Malpica" fights by that name, so the heights row is her; the details row is the odd one out
    load_with_extras(
        db,
        bouts=[("Tyrell Fortune vs. Alan Alpha", "Heavyweight Bout"),
               ("Regina Malpica vs. Ben Beta", "Flyweight Bout")],
        tott=TYRELL,
        details=[("tf01", "Tyrell,Fortune,")],
    )
    build_identity(db)
    assert db.execute("select count(*) from src.fighter_name_conflict").fetchone()[0] == 0


def test_conflicts_are_rebuilt_not_accumulated(db):
    load_with_extras(
        db, bouts=[("Tyrell Fortune vs. Alan Alpha", "Heavyweight Bout")], tott=TYRELL,
        details=[("tf01", "Tyrell,Fortune,")],
    )
    build_identity(db)
    build_identity(db)
    assert db.execute("select count(*) from src.fighter_name_conflict").fetchone()[0] == 1
    reset(db)
    load_fixture_csvs(db)  # the plain fixtures: no conflict left
    build_identity(db)
    assert db.execute("select count(*) from src.fighter_name_conflict").fetchone()[0] == 0
