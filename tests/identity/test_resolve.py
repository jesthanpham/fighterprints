from datetime import date

from ufc.identity.resolve import Appearance, FighterRecord, normalize_name, resolve, weight_class_lbs

SILVA_125 = FighterRecord("294aa73dbf37d281", "Bruno Silva", 125, date(1990, 3, 16))
SILVA_185 = FighterRecord("12ebd7d157e91701", "Bruno Silva", 185, date(1989, 7, 13))


def one(name, weight_class, fighters, aliases=None, event_date=date(2024, 4, 13)):
    [r] = resolve([Appearance("f1", name, weight_class, event_date)], fighters, aliases or {})
    return r


def test_normalize_name():
    assert normalize_name("Kai Kamaka III") == "kai kamaka"
    assert normalize_name("Waldo Cortes-Acosta") == "waldo cortes acosta"
    assert normalize_name("José Aldo") == "jose aldo"
    assert normalize_name("  Levi Rodrigues Jr. ") == "levi rodrigues"


def test_weight_class_lbs():
    assert weight_class_lbs("UFC Lightweight Title Bout") == 155
    assert weight_class_lbs("Women's Flyweight Bout") == 125
    assert weight_class_lbs("Light Heavyweight Bout") == 205
    assert weight_class_lbs("Heavyweight Bout") == 265
    assert weight_class_lbs("Catch Weight Bout") is None


def test_single_exact_name():
    r = one("Alan Alpha", "Lightweight Bout", [FighterRecord("aa01", "Alan Alpha", 155, None)])
    assert (r.fighter_id, r.method) == ("aa01", "exact")


def test_duplicate_name_resolved_by_weight():
    fighters = [SILVA_125, SILVA_185]
    r = one("Bruno Silva", "Flyweight Bout", fighters)
    assert (r.fighter_id, r.method) == ("294aa73dbf37d281", "exact_weight")
    r = one("Bruno Silva", "Middleweight Bout", fighters)
    assert (r.fighter_id, r.method) == ("12ebd7d157e91701", "exact_weight")


def test_duplicate_name_resolved_by_age():
    old = FighterRecord("old1", "Michael McDonald", 155, date(1965, 2, 6))
    young = FighterRecord("young1", "Michael McDonald", 155, date(1991, 1, 15))
    r = one("Michael McDonald", "Lightweight Bout", [old, young])
    assert (r.fighter_id, r.method) == ("young1", "exact_age")


def test_misspelling_resolved_fuzzy():
    r = one("Rafael Cerquiera", "Flyweight Bout", [FighterRecord("rc01", "Rafael Cerqueira", 125, None)])
    assert (r.fighter_id, r.method) == ("rc01", "fuzzy")


def test_fuzzy_needs_same_weight():
    r = one("Rafael Cerquiera", "Heavyweight Bout", [FighterRecord("rc01", "Rafael Cerqueira", 125, None)])
    assert (r.fighter_id, r.method) == (None, "unresolved")


def test_suffix_resolved_normalized():
    r = one("Kai Kamaka III", "Featherweight Bout", [FighterRecord("kk01", "Kai Kamaka", 145, None)])
    assert (r.fighter_id, r.method) == ("kk01", "normalized")


def test_alias_wins_over_fuzzy():
    fighters = [FighterRecord("pf01", "Patricio Freire", 145, None)]
    r = one("Patricio Pitbull", "Featherweight Bout", fighters, aliases={"Patricio Pitbull": "pf01"})
    assert (r.fighter_id, r.method) == ("pf01", "alias")


def test_unresolvable_is_recorded():
    r = one("Nobody Known", "Lightweight Bout", [FighterRecord("aa01", "Alan Alpha", 155, None)])
    assert (r.fighter_id, r.method) == (None, "unresolved")
    assert r.name_as_written == "Nobody Known"


def test_same_name_off_division_goes_to_the_clearly_nearest_weight():
    """UFC 243: a bantamweight bout (135) between a 125 lb and a 185 lb Bruno Silva, both of fighting age."""
    r = one("Bruno Silva", "Bantamweight Bout", [SILVA_125, SILVA_185], event_date=date(2019, 10, 5))
    assert (r.fighter_id, r.method) == ("294aa73dbf37d281", "exact_nearest_weight")
    r = one("Bruno Silva", "Bantamweight Bout", [SILVA_185, SILVA_125], event_date=date(2019, 10, 5))
    assert r.fighter_id == "294aa73dbf37d281"  # the order of the fighter list doesn't matter


def test_nearest_weight_leaves_a_close_call_unresolved():
    # 155 is 30 lb from both
    r = one("Bruno Silva", "Lightweight Bout", [SILVA_125, SILVA_185])
    assert (r.fighter_id, r.method) == (None, "unresolved")
    # 135 vs 125 and 155: nearer by only 10 lb, inside the margin
    near = FighterRecord("n155", "Bruno Silva", 155, date(1990, 1, 1))
    r = one("Bruno Silva", "Bantamweight Bout", [SILVA_125, near])
    assert (r.fighter_id, r.method) == (None, "unresolved")


def test_nearest_weight_needs_every_weight():
    no_weight = FighterRecord("nw", "Bruno Silva", None, date(1990, 1, 1))
    r = one("Bruno Silva", "Bantamweight Bout", [SILVA_125, no_weight])
    assert (r.fighter_id, r.method) == (None, "unresolved")
    r = one("Bruno Silva", "Catch Weight Bout", [SILVA_125, SILVA_185])  # the bout has no weight either
    assert (r.fighter_id, r.method) == (None, "unresolved")


def test_age_still_comes_before_nearest_weight():
    old = FighterRecord("old", "Bruno Silva", 140, date(1950, 1, 1))  # nearest weight, but 69 on the day
    young = FighterRecord("young", "Bruno Silva", 185, date(1990, 1, 1))
    r = one("Bruno Silva", "Bantamweight Bout", [old, young], event_date=date(2019, 10, 5))
    assert (r.fighter_id, r.method) == ("young", "exact_age")
