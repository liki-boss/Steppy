"""The word reader: what the tenant's words say, read by plain code (no model).

It runs on the live transcript while the tenant is still speaking, so the chips and
the count can move within ~100 ms. When it and Gemini disagree on a field it read
(numbers, BHK, areas), the reader's version stands.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .model import Anchor, Brief
from .places import LOCALITIES, LOCALITY_ALIASES, WORKPLACES, norm

# ---------- numbers ----------

UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    # Hindi (romanised)
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "che": 6, "saat": 7,
    "aath": 8, "nau": 9, "das": 10, "pandrah": 15, "bees": 20, "pachees": 25, "pachis": 25, "tees": 30,
    "chalis": 40, "chaalis": 40, "pachas": 50, "pachaas": 50,
    # Kannada (romanised)
    "ondu": 1, "eradu": 2, "mooru": 3, "nalku": 4, "naalku": 4, "aidu": 5, "hattu": 10,
    "ippattu": 20, "ippattaidu": 25, "moovattu": 30, "nalavattu": 40, "aivattu": 50,
}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
THOUSAND = r"(?:k|thousand|thousands|grand|hazaar|hazar|hajaar|hajar|saavira|savira|sāvira)"
LAKH = r"(?:lakh|lakhs|lac|lacs|l)"
# Words that are numbers in Hindi but ordinary words in English: only read as numbers
# right before a BHK word or a money unit ("do bhk", "das hazaar").
AMBIGUOUS = {"do", "che", "char", "das", "nau", "saat", "teen"}
_NUM_CONTEXT = re.compile(
    r"^\s*(bhk|bhks|bedroom|bedrooms|bed|rk|k\b|thousand|hazaar|hazar|hajaar|hajar|saavira|savira|lakh|lac)", re.I)


def words_to_digits(text: str) -> str:
    """'twenty five thousand' -> '25 thousand'; 'pachees hazaar' -> '25 hazaar'."""
    toks = re.split(r"(\s+|-|[,.;:!?])", text)
    out, i = [], 0
    while i < len(toks):
        t = toks[i].lower()
        if t in AMBIGUOUS and not _NUM_CONTEXT.match("".join(toks[i + 1:i + 4])):
            out.append(toks[i])
            i += 1
            continue
        if t in TENS or t in UNITS:
            val = TENS.get(t, UNITS.get(t))
            j = i + 1
            # "twenty five" / "twenty-five"
            if t in TENS:
                k = j
                while k < len(toks) and toks[k].strip() in ("", "-"):
                    k += 1
                if k < len(toks) and toks[k].lower() in UNITS and UNITS[toks[k].lower()] < 10:
                    val += UNITS[toks[k].lower()]
                    j = k + 1
            # "one" as an article ("one bedroom") stays a number; "a" is never a number
            out.append(str(val))
            i = j
            continue
        out.append(toks[i])
        i += 1
    return "".join(out)


# ---------- the result of reading ----------

@dataclass
class Changes:
    set: dict = field(default_factory=dict)     # field -> value
    clear: set = field(default_factory=lambda: set())  # fields to reset (lambda: `set` is shadowed above)
    reset: bool = False
    add_localities: bool = False                # "also" / "or": add instead of replace
    budget_delta: Optional[int] = None          # "5k more"

    def fields(self) -> set:
        return set(self.set) | set(self.clear) | ({"budget"} if self.budget_delta else set())

    def empty(self) -> bool:
        return not (self.set or self.clear or self.reset or self.budget_delta)


NICE_MARK = re.compile(r"\b(would be nice|nice to have|if possible|preferably|prefer|ideally|bonus|not a must|optional)\b")
NEG_BEFORE = re.compile(r"\b(not|no|except|avoid|anything but|don t want|dont want|nothing in|other than)\s+"
                        r"(?:(?!maybe|but|or|and|instead|rather|prefer|try)\w+\s+){0,2}$")
# "Is the second one furnished?" asks about a listing; it is not a new preference.
ASKS_ABOUT_LISTING = re.compile(r"\b(is|does|has|are|what about|how about) (the |that |this )?"
                                r"(first|second|third|1st|2nd|3rd|last|that|this|it)\b")

RESET = re.compile(r"\b(start over|reset|from scratch|new search|start again)\b")
CLEAR = {
    "budget": re.compile(r"\b(budget (doesn t|does not|don t) matter|no budget|any budget|forget the budget|budget is flexible|whatever the rent)\b"),
    "localities": re.compile(r"\b(anywhere|any area|any locality|any place|(area|location) (doesn t|does not) matter)\b"),
    "bhk": re.compile(r"\b(any bhk|bhk (doesn t|does not) matter|any size)\b"),
    "furnishing": re.compile(r"\b(furnishing (doesn t|does not|don t) matter|any furnishing|furnished or not)\b"),
    "pets": re.compile(r"\b(no pets?|don t have (a |any )?(pets?|dog|cat)|without (a )?(pet|dog|cat))\b"),
    "owner_only": re.compile(r"\b(broker is (fine|ok|okay)|agents? (are|is) (fine|ok|okay))\b"),
}

BHK_WORD = r"(?:bhk|bhks|b h k|bedroom|bedrooms|bed room|bed rooms|bed)"
OWNER = re.compile(r"\b(owner only|only owners?|owners only|directly from (the )?owner|direct owner|no broker|no brokers|no brokerage|without (a )?broker|skip the broker|no agents?)\b")
PETS = re.compile(r"\b(dog|dogs|cat|cats|pet|pets|puppy|kitten|pet friendly)\b")
FAMILY = re.compile(r"\b(family|wife|husband|kids|children|parents|married|my spouse)\b")
BACHELOR = re.compile(r"\b(bachelor|bachelors|just me|alone|by myself|flatmates?|roommates?|single (guy|girl|man|woman|person))\b")
NICE_THINGS = {
    "parking": r"\b(parking|car park)\b", "gym": r"\bgym\b", "pool": r"\b(pool|swimming)\b",
    "balcony": r"\bbalcony\b", "lift": r"\b(lift|elevator)\b", "power backup": r"\b(power backup|backup)\b",
    "gated community": r"\bgated\b", "quiet": r"\b(quiet|peaceful|calm)\b",
}
DEPOSIT = re.compile(r"\b(deposit|advance)\b")
NOT_MONEY_AFTER = re.compile(rf"^\s*(?:{BHK_WORD}|rk|min|mins|minutes|km|kms|kilometres|kilometers|sq|sqft|square|floor|floors|years?|months?|people|members|days?)\b")


def _money(text: str) -> tuple[Optional[int], Optional[bool], Optional[int]]:
    """Find the rent the tenant named. Returns (amount, flexible, delta)."""
    t = text
    # relative: "5k more", "increase by 5k", "5 thousand less"
    m = re.search(rf"\b(?:increase (?:it |the budget )?by |add )?(\d+(?:\.\d+)?)\s*{THOUSAND}\s*(more|extra|higher|less|lower|cheaper)\b", t)
    if m:
        d = int(float(m.group(1)) * 1000)
        return None, None, -d if m.group(2) in ("less", "lower", "cheaper") else d

    best = None
    flex = None
    # range: "between 20 and 25k", "20 to 25 thousand"
    r = re.search(rf"\b(?:between\s+)?(\d+(?:\.\d+)?)\s*{THOUSAND}?\s*(?:and|to|-)\s*(\d+(?:\.\d+)?)\s*({THOUSAND}|{LAKH})\b", t)
    if r:
        unit = 100000 if re.fullmatch(LAKH, r.group(3)) else 1000
        best, flex = int(float(r.group(2)) * unit), False
    for m in re.finditer(rf"(₹|rs\.?|inr|rupees)?\s*(\d+(?:\.\d+)?)\s*({THOUSAND}|{LAKH})?\b", t):
        raw, unit = m.group(2), m.group(3)
        before = t[max(0, m.start() - 40):m.start()]
        after = t[m.end():m.end() + 14]
        if NOT_MONEY_AFTER.match(after):
            continue
        near = before[-30:]
        dep = [x.end() for x in DEPOSIT.finditer(near)]
        rent_kw = [x.end() for x in re.finditer(r"\b(rent|budget)\b", near)]
        if dep and (not rent_kw or dep[-1] > rent_kw[-1]):
            continue
        n = float(raw.replace(",", ""))
        budgety = (
            re.search(r"\b(under|below|less than|within|max|maximum|upto|up to|not more than|around|about|"
                      r"roughly|approx|approximately|budget|rent|is|of)\s*$", before.strip()) is not None
            or re.match(r"^\s*(ke andar|ke neeche|tak|max|or less|and below|ish|or so)\b", after) is not None)
        if unit and re.fullmatch(LAKH, unit):
            if unit == "l" and not budgety:
                continue
            val = int(n * 100000)
        elif unit:
            val = int(n * 1000)
        elif n >= 3000:
            val = int(n)
        elif budgety and 3 <= n < 200:
            val = int(n * 1000)
        else:
            continue
        if not (3000 <= val <= 1_000_000):
            continue
        if best is None or r is None:
            best = val
            flex = bool(re.search(r"\b(around|about|roughly|approx|approximately|ish|or so)\b", before[-20:] + " " + after))
    return best, flex, None


def read(text: str) -> Changes:
    """Read one utterance (or the running transcript of the current turn)."""
    ch = Changes()
    digits = words_to_digits(text)
    t = re.sub(r"\s+", " ", " " + norm(digits) + " ")
    if not t.strip():
        return ch
    # money keeps ₹, decimals and thousands separators that norm() would drop
    tm = re.sub(r"(?<=\d),(?=\d)", "", digits.lower().replace("₹", " ₹"))
    tm = re.sub(r"[^\w₹.\s]", " ", tm)
    tm = re.sub(r"\s+", " ", " " + tm + " ")
    if RESET.search(t):
        ch.reset = True
    for f, rx in CLEAR.items():
        if rx.search(t):
            ch.clear.add(f)

    # BHK
    bhks = set()
    for m in re.finditer(rf"\b(\d)\s*(?:or|and|/)\s*(\d)\s*{BHK_WORD}\b", t):
        bhks |= {int(m.group(1)), int(m.group(2))}
    for m in re.finditer(rf"\b(\d)\s*{BHK_WORD}\b", t):
        bhks.add(int(m.group(1)))
    if re.search(r"\b(1 ?rk|one rk|studio)\b", t):
        bhks.add(0)
    if re.search(rf"\bsingle {BHK_WORD}\b", t):
        bhks.add(1)
    if bhks and "bhk" not in ch.clear:
        ch.set["bhk"] = sorted(b for b in bhks if 0 <= b <= 5)

    # Budget
    if "budget" not in ch.clear:
        amount, flex, delta = _money(tm)
        if delta:
            ch.budget_delta = delta
        elif amount:
            ch.set["budget"] = amount
            ch.set["budget_flexible"] = bool(flex)

    # Commute limit
    m = re.search(r"\b(?:within|under|less than|max|maximum|not more than)\s+(\d{1,3})\s*(?:min|mins|minutes)\b", t)
    if m:
        ch.set["max_commute_min"] = int(m.group(1))

    # Workplace anchor
    for name, (lat, lng, aliases) in WORKPLACES.items():
        if any(re.search(rf"\b{re.escape(a)}\b", t) for a in aliases):
            ch.set["anchor"] = Anchor(name=name, lat=lat, lng=lng)
            break

    # Localities (with negation)
    wanted, unwanted = [], []
    for alias, canon in _locality_terms():
        for m in re.finditer(rf"\b{re.escape(alias)}\b", t):
            if canon in wanted or canon in unwanted:
                continue
            if NEG_BEFORE.search(t[:m.start()]):
                unwanted.append(canon)
            else:
                wanted.append(canon)
    for canon in _fuzzy_localities(t):
        if canon not in wanted and canon not in unwanted:
            wanted.append(canon)
    if "anchor" in ch.set:  # "Embassy Tech Village" shouldn't also read as a locality
        wanted = [w for w in wanted if w.lower() not in ch.set["anchor"].name.lower()]
    if wanted and "localities" not in ch.clear:
        ch.set["localities"] = wanted
        ch.add_localities = bool(re.search(r"\b(also|or|as well|too)\b", t))
    if unwanted:
        ch.set["exclude_localities"] = unwanted

    if ASKS_ABOUT_LISTING.search(t):
        # a question about a home on screen: leave preferences alone, Gemini answers it
        return ch

    # Pets
    if "pets" not in ch.clear and PETS.search(t):
        ch.set["pets"] = True

    # Furnishing
    furn = None
    if re.search(r"\bsemi ?furnished\b", t):
        furn = "semi"
    elif re.search(r"\bun ?furnished\b|\bnot furnished\b|\bempty flat\b", t):
        furn = "unfurnished"
    elif re.search(r"\b(fully ?)?furnished\b", t):  # also "#FullyFurnished"
        furn = "furnished"
    if furn and "furnishing" not in ch.clear:
        ch.set["furnishing"] = furn
        ch.set["furnishing_must"] = not NICE_MARK.search(t)

    # Who's moving in
    if FAMILY.search(t):
        ch.set["tenant"] = "family"
    elif BACHELOR.search(t):
        ch.set["tenant"] = "bachelor"

    # Owners only
    if OWNER.search(t) and "owner_only" not in ch.clear:
        ch.set["owner_only"] = True

    # Nice-to-haves we can rank on but not filter
    nice = [k for k, rx in NICE_THINGS.items() if re.search(rx, t)]
    if nice:
        ch.set["nice"] = nice
    return ch


def _locality_terms() -> list[tuple[str, str]]:
    terms = [(norm(c), c) for c in LOCALITIES] + [(a, c) for a, c in LOCALITY_ALIASES.items()]
    return sorted(set(terms), key=lambda x: -len(x[0]))


def _fuzzy_localities(t: str) -> list[str]:
    """One-letter slips in long single-word area names ('Kormangala', 'Whitfield')."""
    singles = {norm(c): c for c in LOCALITIES if " " not in c and len(c) >= 7}
    found = []
    for tok in set(t.split()):
        if len(tok) < 7 or tok in singles:
            continue
        for w, canon in singles.items():
            if tok[0] == w[0] and abs(len(tok) - len(w)) <= 1 and _edit1(tok, w):
                found.append(canon)
    return found


def _edit1(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


# ---------- applying changes to the brief ----------

def apply(brief: Brief, ch: Changes) -> Brief:
    b = Brief() if ch.reset else brief.copy()
    defaults = Brief()
    for f in ch.clear:
        if f == "furnishing":
            b.furnishing, b.furnishing_must = None, False
        elif f == "budget":
            b.budget, b.budget_flexible = None, False
        elif f == "localities":
            b.localities, b.exclude_localities = [], []
        else:
            setattr(b, f, getattr(defaults, f))
    if ch.budget_delta and b.budget:
        b.budget = max(3000, b.budget + ch.budget_delta)
    for f, v in ch.set.items():
        if f == "localities":
            merged = (b.localities + [x for x in v if x not in b.localities]) if ch.add_localities else list(v)
            b.localities = [x for x in merged if x not in b.exclude_localities or x in v]
            b.exclude_localities = [x for x in b.exclude_localities if x not in v]
        elif f == "exclude_localities":
            b.exclude_localities = sorted(set(b.exclude_localities) | set(v))
            b.localities = [x for x in b.localities if x not in v]
        elif f == "nice":
            b.nice = b.nice + [x for x in v if x not in b.nice]
        else:
            setattr(b, f, v)
    return b
