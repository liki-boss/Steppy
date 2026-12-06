"""What a listing says beyond rent and size, and what to ask the owner when it says nothing.

Two halves:
- Extraction (at snapshot build time): portal fields become `details` (floor, bathrooms,
  parking, maintenance, move-in date…), and fixed patterns over the listing's own text become
  short `mentions` ("power backup", "24x7 water"). The description itself is never stored.
- Questions (during the conversation): a tenant's question about a home is matched to a
  topic. If the listing answers it, the answer is the listing's own fact, with its portal.
  If not, the topic's owner question goes on the tenant's list for the owner. Nothing is
  guessed: no match means "the listing doesn't say".
"""
from __future__ import annotations

import re
from typing import Any, Optional

# ---------- mentions: fixed patterns over the listing's own text ----------

# key -> (spoken label, pattern). A mention counts only when it isn't negated ("no lift").
MENTIONS: dict[str, tuple[str, str]] = {
    "power_backup": ("power backup", r"power\s*back\s*-?\s*up|generator|\bdg\s*backup|inverter"),
    "water_24x7": ("24x7 water", r"24\s*(x|/|hrs?|hours?)\s*7?\s*water|water\s*(supply\s*)?(24|round the clock)|24\s*hours?\s*water"),
    "cauvery_water": ("Cauvery water", r"\bcauvery\b|\bkaveri\b|bwssb"),
    "borewell": ("borewell water", r"bore\s*-?\s*well"),
    "lift": ("lift", r"\blifts?\b|\belevators?\b"),
    "gated": ("gated society", r"gated\s*(community|society|complex)"),
    "security": ("security", r"\bsecurity\b(?!\s*deposit)|\bwatchman\b|\bguards?\b"),
    "cctv": ("CCTV", r"\bcctv\b"),
    "car_parking": ("car parking", r"car\s*parking|covered\s*parking|parking\s*for\s*(a\s*)?car|\bcar\s*park\b"),
    "bike_parking": ("two-wheeler parking", r"(bike|two\s*-?\s*wheeler|2\s*wheeler)\s*parking"),
    "gym": ("gym", r"\bgym(nasium)?\b"),
    "pool": ("swimming pool", r"swimming\s*pool|\bpool\b"),
    "clubhouse": ("clubhouse", r"club\s*house"),
    "garden": ("garden or park", r"\bgarden\b|(?<!tech )(?<!it )(?<!business )(?<!software )\bpark\b(?!ing|\s*road)|green\s*area"),
    "play_area": ("children's play area", r"play\s*(area|ground)|kids?\s*play"),
    "near_metro": ("near a metro station", r"(near|close to|walk(able)? to|walking distance (to|from)|\d+\s*(m|mins?|km)\s*(from|to))\s*(the\s*)?(namma\s*)?metro|metro\s*station\s*(is\s*)?(near|close|nearby|walking)"),
    "near_tech_park": ("near a tech park", r"(near|close to|walk(able)? to)\s*[\w\s]{0,25}tech\s*park"),
    "modular_kitchen": ("modular kitchen", r"modular\s*kitchen"),
    "wardrobes": ("wardrobes", r"wardrobes?"),
    "geyser": ("geyser", r"geysers?"),
    "ac": ("air conditioning", r"\bac\b|air\s*-?\s*condition"),
    "fridge": ("fridge", r"\bfridge\b|refrigerator"),
    "washing_machine": ("washing machine", r"washing\s*machine"),
    "piped_gas": ("piped gas", r"(piped|pipeline)\s*gas|gas\s*pipeline|\bpng\b"),
    "vaastu": ("Vaastu compliant", r"\bvaa?stu\b"),
    "balcony": ("balcony", r"balcon(y|ies)"),
    "negotiable": ("rent negotiable", r"negotiable|\bnego\b"),
    "no_brokerage": ("no brokerage", r"no\s*brokerage|without\s*brokers?|zero\s*brokerage|brokers?\s*(please\s*)?(excuse|don'?t)"),
    "ready_to_move": ("ready to move in", r"ready\s*to\s*move|immediate(ly)?\s*(available|possession|occupancy)|available\s*immediately"),
    "veg_only": ("vegetarians only", r"\bveg(etarian)?s?\s*only\b|only\s*veg(etarian)?s?\b|pure\s*veg"),
    "nonveg_ok": ("non-veg allowed", r"non\s*-?\s*veg(etarian)?\s*(allowed|ok|fine)"),
    "family_only": ("families only", r"famil(y|ies)\s*only|only\s*famil(y|ies)"),
    "bachelors_ok": ("bachelors allowed", r"bachelors?\s*(allowed|welcome|ok|preferred)"),
    "pets_ok": ("pets allowed", r"pets?\s*(allowed|friendly|ok|welcome)"),
    "no_pets": ("no pets", r"no\s*pets?|pets?\s*not\s*allowed"),
}
_NEG = re.compile(r"(\bno|\bnot|\bwithout|\bnon)\W{0,3}(\w+\W{0,2}){0,1}$", re.I)
_RX = {k: re.compile(p, re.I) for k, (_, p) in MENTIONS.items()}
_SELF_NEGATIVE = {"no_pets", "no_brokerage", "nonveg_ok"}   # patterns that already contain "no"/"non"


def find_mentions(*texts: Optional[str]) -> list[str]:
    """Mention keys the listing's own text states (positively)."""
    blob = " ".join(t for t in texts if t)
    if not blob:
        return []
    out = []
    for k, rx in _RX.items():
        for m in rx.finditer(blob):
            before = blob[max(0, m.start() - 14):m.start()]
            if k not in _SELF_NEGATIVE and _NEG.search(before):
                continue
            out.append(k)
            break
    if "no_pets" in out and "pets_ok" in out:
        out = [k for k in out if k not in ("no_pets", "pets_ok")]  # contradictory: say nothing
    if "veg_only" in out and "nonveg_ok" in out:
        out = [k for k in out if k not in ("veg_only", "nonveg_ok")]
    return out


def mention_label(key: str) -> str:
    return MENTIONS.get(key, (key, ""))[0]


# ---------- details: portal fields and the portal's own templated sentences ----------

_N = r"(\d{1,2})"


def details_from_text(text: Optional[str]) -> dict[str, Any]:
    """Housing.com descriptions are templated ("on floor 1 out of a total 13 floors", "2 bathroom",
    "East facing"). Read only those exact shapes."""
    if not text:
        return {}
    t = " ".join(text.split())
    d: dict[str, Any] = {}
    m = re.search(rf"\bon (?:the )?(?:floor )?{_N}(?:st|nd|rd|th)?(?: floor)?\b.{{0,40}}?total (?:of )?{_N} floors", t, re.I)
    if m:
        d["floor"], d["total_floors"] = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"\bon the ground floor\b", t, re.I)
        if m:
            d["floor"] = 0
    m = re.search(rf"{_N} bathrooms?\b", t, re.I)
    if m:
        d["bathrooms"] = int(m.group(1))
    m = re.search(rf"{_N} balcon(?:y|ies)\b", t, re.I)
    if m:
        d["balconies"] = int(m.group(1))
    m = re.search(r"\b(north|south|east|west)(?:[\s-](east|west))?[\s-]facing\b", t, re.I)
    if m:
        d["facing"] = "-".join(x.capitalize() for x in m.groups() if x)
    m = re.search(rf"(?:property|building) is {_N} years? old", t, re.I)
    if m:
        d["building_age"] = f"{m.group(1)} years"
    return d


def details_from_portal(row: dict) -> dict[str, Any]:
    """MagicBricks / 99acres fields (cliqtomedia actor) that a tenant asks about."""
    d: dict[str, Any] = {}

    def num(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return None

    for src, dst in (("bathrooms", "bathrooms"), ("balconies", "balconies"), ("floor", "floor"),
                     ("totalFloors", "total_floors")):
        v = num(row.get(src))
        if v is not None:
            d[dst] = v
    if str(row.get("floor", "")).lower().startswith("ground"):
        d["floor"] = 0
    for src, dst in (("facing", "facing"), ("parking", "parking"), ("waterSupply", "water_supply"),
                     ("powerSupply", "power_supply"), ("constructionAge", "building_age"),
                     ("availability", "available_from"), ("flooring", "flooring"),
                     ("projectName", "society")):
        v = row.get(src)
        if v not in (None, "", "None"):
            d[dst] = str(v).strip()
    m = num(row.get("maintenance"))
    if m:
        period = (row.get("maintenancePeriod") or "Monthly").strip()
        d["maintenance"] = f"₹{m:,} {period.lower()}"
    return d


# ---------- topics: a tenant's question -> what the listing says, or what to ask the owner ----------

# name: (question pattern, detail keys, mention keys, listing fields, the owner question)
TOPICS: dict[str, tuple[str, list[str], list[str], list[str], str]] = {
    "water": (r"water|bore\s*well|cauvery|kaveri|tanker", ["water_supply"], ["water_24x7", "cauvery_water", "borewell"], [],
              "Where does the water come from (Cauvery, borewell or tanker), and is it available 24 hours?"),
    "power": (r"power|back\s*-?up|electric|inverter|generator|power\s*cut|load\s*shedding", ["power_supply"], ["power_backup"], [],
              "Is there power backup, and does it cover the whole flat or only lights and fans?"),
    "parking": (r"parking|\bcar\b|\bbikes?\b|scooter|two\s*-?\s*wheeler", ["parking"], ["car_parking", "bike_parking"], [],
                "Is there parking for a car or a two-wheeler, covered or open, and is it included in the rent?"),
    "lift": (r"\blifts?\b|elevator|stairs", [], ["lift"], [],
             "Is there a lift in the building?"),
    "floor": (r"\bfloors?\b|storey|ground floor|top floor|penthouse", ["floor", "total_floors"], [], [],
              "Which floor is the flat on, and how many floors does the building have?"),
    "facing": (r"facing|vaa?stu|sunlight|direction|ventilation|airy", ["facing"], ["vaastu"], [],
               "Which way does the flat face, and does it get good sunlight?"),
    "bathrooms": (r"bath\s*rooms?|toilets?|washrooms?|attached bath", ["bathrooms"], [], [],
                  "How many bathrooms are there?"),
    "balcony": (r"balcon", ["balconies"], ["balcony"], [],
                "How many balconies are there?"),
    "maintenance": (r"maintenance|society charge|association|common area charge", ["maintenance"], [], [],
                    "Is maintenance included in the rent? If not, how much is it each month?"),
    "move_in": (r"availab|move\s*-?\s*in|possession|vacant|\bready\b|when can|from when|which date|start date|shift in",
                ["available_from"], ["ready_to_move"], [],
                "From what date is it available to move in?"),
    "agreement": (r"lock\s*-?\s*in|notice period|agreement|lease|contract|how long|minimum stay|registration",
                  [], [], [], "What are the lock-in and notice periods in the rent agreement, and how much is the yearly increase?"),
    "brokerage": (r"broker|commission", [], ["no_brokerage"], ["listed_by"],
                  "Is there any brokerage or agent fee? If so, how much?"),
    "deposit": (r"deposit|advance", [], [], ["deposit"],
                "What is the deposit, and what gets deducted from it (painting, cleaning) when moving out?"),
    "pets": (r"\bpets?\b|\bdogs?\b|\bcats?\b|pupp", [], ["pets_ok", "no_pets"], ["pets"],
             "Are pets allowed?"),
    "food": (r"non\s*-?\s*veg|\bveg\b|vegetarian|\bmeat\b|\beggs?\b|\bfish\b|chicken|cook", [], ["veg_only", "nonveg_ok"], [],
             "Is non-vegetarian cooking allowed?"),
    "tenant": (r"bachelor|family|families|couple|single|girls|boys|friends|unmarried|working professional", [],
               ["family_only", "bachelors_ok"], ["tenant_pref"],
               "Are bachelors fine, or is it for families only?"),
    "guests": (r"guests?|visitors?|parents|relatives|stay over|overnight", [], [], [],
               "Are there any rules about guests or family staying over?"),
    "furnishing": (r"furnish|\bac\b|air\s*-?\s*con|fridge|refrigerator|washing machine|wardrobe|geyser|sofa|\bbeds?\b|\btv\b|"
                   r"microwave|stove|chimney|curtains?|\bfans?\b|lights?|kitchen|appliance",
                   [], ["modular_kitchen", "wardrobes", "geyser", "ac", "fridge", "washing_machine"], ["furnishing"],
                   "Exactly which furniture and appliances are included?"),
    "security": (r"secur|gated|guard|watchman|cctv", [], ["gated", "security", "cctv"], [],
                 "Is it a gated building, with a guard or CCTV?"),
    "area_safety": (r"\bsafe\b|safety|at night|late night|for women|street ?lights?|well lit", [], [], [],
                    "How does the street feel late at night: is it well lit, with people around?"),
    "amenities": (r"\bgym|pool|swimming|club\s*house|play\s*(area|ground)|garden|\bpark\b|amenit|facilit", [],
                  ["gym", "pool", "clubhouse", "garden", "play_area"], ["amenities"],
                  "Which amenities (gym, pool, clubhouse) can tenants use, and is there an extra charge?"),
    "transport": (r"metro|\bbus\b|station|train|transport|auto|cab|connectivity", [], ["near_metro"], [],
                  "How far is the nearest metro station or bus stop?"),
    "nearby": (r"school|hospital|market|grocer|supermarket|\bmall|shops?|restaurant|pharmac|nearby|around the", [], [], [],
               "What's within walking distance: groceries, pharmacies, schools, hospitals?"),
    "internet": (r"internet|wi\s*-?\s*fi|broadband|fib(re|er)|airtel|\bjio\b|\bact\b", [], [], [],
                 "Which broadband providers are available in the building?"),
    "gas": (r"\bgas\b|pipeline|cylinder|\blpg\b|\bpng\b", [], ["piped_gas"], [],
            "Is there piped gas, or a cylinder connection?"),
    "age": (r"\bhow old\b|\bage\b|\bnew building|construct|built in|renovat", ["building_age"], [], [],
            "How old is the building, and was the flat recently painted or renovated?"),
    "size": (r"sq\s*\.?\s*ft|square|size|how big|carpet|built\s*-?\s*up|spacious", [], [], ["sqft"],
             "What is the carpet area of the flat?"),
    "flooding": (r"flood|water\s*-?\s*log|rain|monsoon|drainage|seepage|leak|damp", [], [], [],
                 "Does the street or basement flood in the monsoon, and is there any seepage in the flat?"),
    "noise": (r"noise|noisy|quiet|traffic|main road|construction nearby|peaceful", [], [], [],
              "Is the flat on a main road, and is there construction work nearby?"),
    "negotiable": (r"negotia|discount|reduce|lower|less rent|final price|best price|bargain", [], ["negotiable"], [],
                   "Is the rent negotiable?"),
    "visit": (r"\bvisit|see the (house|flat|home|place)|viewing|\bshow\b|inspection", [], [], [],
              "When can I come to see the flat?"),
    "society": (r"society|apartment name|building name|project|builder|complex", ["society"], [], [],
                "What is the name of the building or society?"),
}
_TOPIC_RX = {k: re.compile(v[0], re.I) for k, v in TOPICS.items()}


def topics_for(question: str) -> list[str]:
    """Topics a question is about, in the order the table lists them."""
    q = question or ""
    return [k for k, rx in _TOPIC_RX.items() if rx.search(q)]


def owner_question(topic: str) -> str:
    return TOPICS[topic][4]


def answer_from_listing(listing, topic: str, money) -> list[str]:
    """What the listing itself says about a topic, as short facts. Empty when it says nothing."""
    _, dkeys, mkeys, fields, _ = TOPICS[topic]
    facts: list[str] = []
    det = getattr(listing, "details", None) or {}
    for k in dkeys:
        if k in det and det[k] not in (None, ""):
            facts.append(_detail_phrase(k, det[k], det))
    if "floor" in dkeys and "total_floors" in det and "floor" not in det:
        facts.append(f"the building has {det['total_floors']} floors")
    ments = set(getattr(listing, "mentions", None) or [])
    for k in mkeys:
        if k in ments:
            facts.append(f"mentions {mention_label(k)}")
    for f in fields:
        v = getattr(listing, f, None)
        if v in (None, "", []):
            continue
        if f == "deposit":
            facts.append(f"deposit {money(v)}" + (f" (about {v / listing.rent:.0f} months' rent)" if listing.rent else ""))
        elif f == "listed_by":
            facts.append({"owner": "listed by the owner", "agent": "listed by an agent",
                          "builder": "listed by the builder"}.get(v, f"listed by {v}"))
        elif f == "pets":
            facts.append("pets allowed" if v else "no pets")
        elif f == "tenant_pref":
            facts.append("prefers families" if v == "family" else "prefers bachelors")
        elif f == "furnishing":
            facts.append({"furnished": "fully furnished", "semi": "semi-furnished", "unfurnished": "unfurnished"}.get(v, v))
        elif f == "sqft":
            facts.append(f"{v:,} sq ft")
        elif f == "amenities":
            hits = [a for a in v if _TOPIC_RX["amenities"].search(a)]
            if hits:
                facts.append("amenities listed: " + ", ".join(hits[:6]))
    return _dedupe(facts)


def _detail_phrase(key: str, v: Any, det: dict) -> str:
    if key == "floor":
        f = "ground floor" if v == 0 else f"floor {v}"
        return f + (f" of {det['total_floors']}" if det.get("total_floors") else "")
    if key == "total_floors":
        return f"{v} floors in the building"
    names = {"water_supply": "water", "power_supply": "power", "parking": "parking", "facing": "faces",
             "available_from": "available from", "maintenance": "maintenance", "building_age": "building age",
             "bathrooms": "bathrooms", "balconies": "balconies", "society": "society", "flooring": "flooring"}
    if key == "facing":
        return f"{v} facing"
    if key == "available_from" and str(v).lower().startswith("immediate"):
        return "available immediately"
    return f"{names.get(key, key)}: {v}"


def _dedupe(xs: list[str]) -> list[str]:
    seen, out = set(), []
    for x in xs:
        if x not in seen:
            seen.add(x)
            out.append(x)
    # "floor 3 of 14" already says the building's height
    if any(x.startswith(("floor ", "ground floor")) and " of " in x for x in out):
        out = [x for x in out if not x.endswith("floors in the building")]
    return out


# ---------- the home card: what the listing says, grouped, and what it doesn't ----------

# Amenity names vary by portal ("Power Back Up", "Gymnasium"); these fold them into one label.
_AMENITY_KEY = {
    "powerbackup": "power backup", "powerbackupavailable": "power backup", "gymnasium": "gym", "gym": "gym",
    "swimmingpool": "swimming pool", "pool": "swimming pool", "clubhouse": "clubhouse", "cctv": "CCTV",
    "cctvsurveillance": "CCTV", "fengshuivaastucompliant": "Vaastu compliant", "vaastucompliant": "Vaastu compliant",
    "pipedgas": "piped gas", "gaspipeline": "piped gas", "lift": "lift", "lifts": "lift", "security": "security",
    "park": "garden or park", "gardenorpark": "garden or park", "petfriendly": "pets allowed",
    "gatedsociety": "gated society", "gatedcommunity": "gated society",
}
# Amenities that belong to a row of their own on the card rather than the amenity list
_ROW_AMENITY = {"reservedparking": "parking", "coveredparking": "parking", "visitorparking": None,
                "24x7water": "water", "watersupply24x7": "water",
                "powerbackup": "power", "powerbackupavailable": "power"}
_RULES = ("pets_ok", "no_pets", "family_only", "bachelors_ok", "veg_only", "nonveg_ok", "no_brokerage", "negotiable")
_ROWS = {"water": ("water_24x7", "cauvery_water", "borewell"), "power": ("power_backup",),
         "parking": ("car_parking", "bike_parking")}


def _move_in(v: Any) -> str:
    """'2026-11-09' -> 'move in from 9 Nov'; 'Immediately' -> 'move in now'; "Dec '26" -> 'move in from Dec 2026'."""
    t = str(v).strip()
    if t.lower().startswith("immediate"):
        return "move in now"
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
        return f"move in from {int(m.group(3))} {months[int(m.group(2)) - 1]}"
    m = re.fullmatch(r"([A-Za-z]{3})\s*'(\d{2})", t)
    return f"move in from {m.group(1)} 20{m.group(2)}" if m else f"move in from {t}"


def _akey(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def card_facts(listing) -> dict[str, Any]:
    """What a home card shows beyond rent: the listing's own facts, grouped, plus the everyday
    things it doesn't mention (so the tenant knows to ask). Only what the listing states."""
    det, men = listing.details or {}, set(listing.mentions or [])
    key = []
    if listing.sqft:
        key.append(f"{listing.sqft:,} sq ft")
    if listing.deposit:
        key.append(f"deposit ₹{listing.deposit:,}")
    for k in ("floor", "bathrooms", "available_from", "building_age"):
        if det.get(k) is not None:
            v = det[k]
            key.append(f"{v} bathroom{'s' if v != 1 else ''}" if k == "bathrooms"
                       else _move_in(v) if k == "available_from"
                       else f"building {str(v).lower()} old" if k == "building_age" and "year" in str(v).lower()
                       else "new building" if k == "building_age"
                       else _detail_phrase(k, v, det))

    rows: dict[str, list[str]] = {"water": [], "power": [], "maintenance": [], "parking": []}
    if det.get("water_supply"):
        rows["water"].append(f"water {str(det['water_supply']).lower()}")
    if det.get("power_supply"):
        rows["power"].append(str(det["power_supply"]).lower().replace("no/rare powercut", "no or rare power cuts"))
    if det.get("maintenance"):
        rows["maintenance"].append(f"{det['maintenance']}")
    if det.get("parking"):
        rows["parking"].append(f"{str(det['parking']).lower()} parking")
    for row, keys in _ROWS.items():
        for k in keys:
            if k in men and not (row == "parking" and det.get("parking")):
                rows[row].append(mention_label(k))

    amenities, seen = [], set()
    for name in [mention_label(k) for k in listing.mentions or [] if k not in _RULES and
                 not any(k in ks for ks in _ROWS.values())] + list(listing.amenities or []):
        k = _akey(name)
        if k in _ROW_AMENITY:
            if _ROW_AMENITY[k] and not rows[_ROW_AMENITY[k]]:
                rows[_ROW_AMENITY[k]].append(name.lower())
            continue
        label = _AMENITY_KEY.get(k, name)
        lk = _akey(label)
        if lk in seen or label == "pets allowed":
            continue
        seen.add(lk)
        amenities.append(label[:1].upper() + label[1:])

    rules = [mention_label(k) for k in _RULES if k in men]
    if listing.pets is True and "pets allowed" not in rules:
        rules.insert(0, "pets allowed")
    elif listing.pets is False and "no pets" not in rules:
        rules.insert(0, "no pets")
    if listing.listed_by:
        rules.append(f"listed by the {listing.listed_by}")

    missing = [label for row, label in (("water", "water supply"), ("maintenance", "maintenance"),
                                        ("parking", "parking"), ("power", "power backup")) if not rows[row]]
    if not listing.deposit:
        missing.append("deposit")
    if listing.pets is None and not ({"pets_ok", "no_pets"} & men):
        missing.append("pets")
    return {"key": key, "rows": {k: _dedupe(v) for k, v in rows.items() if v},
            "amenities": amenities, "rules": rules, "missing": missing}
