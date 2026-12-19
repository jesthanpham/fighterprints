"""Fighter identity resolution: which fighter_id is "<name as written>" in this fight?

Stats and bouts identify fighters by name only; the fighter list has IDs. Rules, in order:
  1. exact name, one candidate                         -> exact
     exact name, several: weight matches the division  -> exact_weight
     exact name, several: only one aged 18-45 that day -> exact_age
     exact name, several: one listed clearly nearest the bout's weight -> exact_nearest_weight
  2. manual alias seed                                  -> alias
  3. normalized name (accents, hyphens, Jr./III)        -> normalized
  4. fuzzy match >= 92 within the same weight           -> fuzzy
  5. exact name in the fighter-details file (first + last), when that names one fighter id         -> details
     (several ids: only if every one's heights-file name agrees with its details name, then the
     tie-break above; never when the heights file has several fighters of that name)
  6. otherwise                                          -> unresolved

The details tier is last so it can only add matches: nothing the earlier tiers resolve changes.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from rapidfuzz import fuzz

FUZZY_THRESHOLD = 92
AGE_WINDOW = (18, 45)
# Last tie-break among same-name fighters: the nearest listed weight must beat the runner-up by this many lb.
NEAREST_WEIGHT_MARGIN_LBS = 20
# Two names refer to one person when two name parts match (equal, or one begins the other, 3+ letters),
# the letters are the same in any order or spacing, or the spelling is this similar (0-100).
NAME_AGREE_RATIO = 85
MIN_PREFIX = 3
SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}
# Longest names first so "Light Heavyweight" wins over "Heavyweight" and "Lightweight".
DIVISIONS = sorted(
    {
        "strawweight": 115, "flyweight": 125, "bantamweight": 135, "featherweight": 145,
        "lightweight": 155, "welterweight": 170, "middleweight": 185, "light heavyweight": 205,
        "heavyweight": 265,
    }.items(),
    key=lambda kv: -len(kv[0]),
)


@dataclass(frozen=True)
class Appearance:
    fight_id: str
    name: str
    weight_class: str
    event_date: date | None


@dataclass(frozen=True)
class FighterRecord:
    fighter_id: str
    name: str
    weight_lbs: int | None
    dob: date | None


@dataclass(frozen=True)
class DetailsRecord:
    """A fighter as the fighter-details file names them (FIRST + LAST)."""

    fighter_id: str
    name: str


@dataclass(frozen=True)
class Resolution:
    fight_id: str
    name_as_written: str
    fighter_id: str | None
    method: str


def normalize_name(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    tokens = re.sub(r"[-.']", " ", plain).split()
    while tokens and tokens[-1] in SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _part_match(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= MIN_PREFIX and (a.startswith(b) or b.startswith(a)))


def names_agree(a: str, b: str) -> bool:
    """True when two spellings can be one person: spacing, order, accents, suffixes, middle names,
    short given names (Ben/Benjamin) and small typos all agree. A shared given name alone does not."""
    ta, tb = normalize_name(a).split(), normalize_name(b).split()
    if not ta or not tb:
        return False
    if sorted("".join(ta)) == sorted("".join(tb)):
        return True
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    free, matched = list(long_), 0
    for part in short:
        hit = next((i for i, other in enumerate(free) if _part_match(part, other)), None)
        if hit is not None:
            free.pop(hit)
            matched += 1
    if matched >= 2:
        return True
    return fuzz.token_sort_ratio(" ".join(ta), " ".join(tb)) >= NAME_AGREE_RATIO


def weight_class_lbs(weight_class: str) -> int | None:
    text = weight_class.lower()
    for division, lbs in DIVISIONS:
        if division in text:
            return lbs
    return None


def _age_on(dob: date | None, when: date | None) -> int | None:
    if dob is None or when is None:
        return None
    return when.year - dob.year - ((when.month, when.day) < (dob.month, dob.day))


def _disambiguate(cands: list[FighterRecord], app: Appearance, lbs: int | None) -> tuple[FighterRecord | None, str]:
    """Pick one of several same-name candidates: exact weight, then age, then a clearly nearest weight."""
    if lbs is not None:
        by_weight = [c for c in cands if c.weight_lbs == lbs]
        if len(by_weight) == 1:
            return by_weight[0], "weight"
    low, high = AGE_WINDOW
    by_age = [c for c in cands if (a := _age_on(c.dob, app.event_date)) is not None and low <= a <= high]
    if len(by_age) == 1:
        return by_age[0], "age"
    # Fighters often move up or down a division, so a bout weight no candidate is listed at can still point to one
    # of them. Only when every weight is known and one candidate is nearer by the margin; close calls stay open.
    if lbs is not None and all(c.weight_lbs is not None for c in cands):
        by_distance = sorted(cands, key=lambda c: abs(c.weight_lbs - lbs))
        gap = abs(by_distance[1].weight_lbs - lbs) - abs(by_distance[0].weight_lbs - lbs)
        if gap >= NEAREST_WEIGHT_MARGIN_LBS:
            return by_distance[0], "nearest_weight"
    return None, ""


def _resolve_one(
    app: Appearance,
    fighters: list[FighterRecord],
    by_name: dict[str, list[FighterRecord]],
    by_norm: dict[str, list[FighterRecord]],
    aliases: dict[str, str],
    known_ids: set[str],
    by_id: dict[str, FighterRecord],
    details_ids: dict[str, list[str]],
    details_names: dict[str, str],
) -> tuple[str | None, str]:
    name = app.name.strip()
    lbs = weight_class_lbs(app.weight_class)

    exact = by_name.get(name, [])
    if len(exact) == 1:
        return exact[0].fighter_id, "exact"
    if len(exact) > 1:
        pick, how = _disambiguate(exact, app, lbs)
        if pick:
            return pick.fighter_id, f"exact_{how}"
    if name in aliases and aliases[name] in known_ids:
        return aliases[name], "alias"
    norm = by_norm.get(normalize_name(name), [])
    if len(norm) == 1:
        return norm[0].fighter_id, "normalized"
    if len(norm) > 1:
        pick, _ = _disambiguate(norm, app, lbs)
        if pick:
            return pick.fighter_id, "normalized"
    if lbs is not None:
        target = normalize_name(name)
        scored = sorted(
            ((fuzz.token_sort_ratio(target, normalize_name(f.name)), f.fighter_id)
             for f in fighters if f.weight_lbs == lbs),
            reverse=True,
        )
        # a clear single best match only: a tie for first place stays unresolved
        if scored and scored[0][0] >= FUZZY_THRESHOLD and (len(scored) == 1 or scored[1][0] < scored[0][0]):
            return scored[0][1], "fuzzy"
    # Last resort: the details file names this fighter. Skipped when the heights file already has several
    # fighters of this name or of its normalized form: that ambiguity stays unresolved.
    ids = details_ids.get(name, [])
    if len(exact) <= 1 and len(norm) <= 1 and ids:
        if len(ids) == 1:
            return ids[0], "details"
        cands = [by_id[i] for i in ids]
        # the tie-break reads weight and birth date from the heights file, so only when that file is about
        # the same person under every id
        if all(names_agree(c.name, details_names[c.fighter_id]) for c in cands):
            pick, _ = _disambiguate(cands, app, lbs)
            if pick:
                return pick.fighter_id, "details"
    return None, "unresolved"


def resolve(
    appearances: list[Appearance],
    fighters: list[FighterRecord],
    aliases: dict[str, str],
    details: Sequence[DetailsRecord] = (),
) -> list[Resolution]:
    by_name: dict[str, list[FighterRecord]] = defaultdict(list)
    by_norm: dict[str, list[FighterRecord]] = defaultdict(list)
    for f in fighters:
        by_name[f.name.strip()].append(f)
        by_norm[normalize_name(f.name)].append(f)
    known_ids = {f.fighter_id for f in fighters}
    by_id = {f.fighter_id: f for f in fighters}
    details_names: dict[str, str] = {}
    details_ids: dict[str, list[str]] = defaultdict(list)
    for d in details:
        if d.fighter_id in known_ids and d.fighter_id not in details_names:  # an id with no heights row is no fighter
            details_names[d.fighter_id] = " ".join(d.name.split())
            details_ids[details_names[d.fighter_id]].append(d.fighter_id)
    out = []
    for app in appearances:
        fighter_id, method = _resolve_one(
            app, fighters, by_name, by_norm, aliases, known_ids, by_id, details_ids, details_names
        )
        out.append(Resolution(app.fight_id, app.name.strip(), fighter_id, method))
    return out
