"""The deal checker: paste any listing (a WhatsApp forward, a Facebook post, a portal page's
text) and get a verdict against the market and the tenant's brief.

The tenant shares the post themselves; nothing is scraped. Phone numbers and emails are
removed before anything is returned, and the post is not stored.
"""
from __future__ import annotations

import json
import os
import re
from typing import Optional

from .listings import parse_pets
from .model import Brief, Listing
from .places import LOCALITIES, LOCALITY_ALIASES, canonical_locality, nearest_locality
from .reader import read
from .search import Market, _bhk, commute_minutes

PHONE = re.compile(r"(?:\+?91[\s-]?)?(?:\d[\s-]?){9,11}\d")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")

SCHEMA = {
    "type": "object",
    "properties": {
        "is_rental_offer": {"type": "boolean", "description": "True if someone is offering a home for rent; false for 'looking for', sale, PG-wanted or spam."},
        "rent": {"type": "integer", "description": "Monthly rent in INR"},
        "deposit": {"type": "integer"},
        "maintenance": {"type": "integer"},
        "bhk": {"type": "integer", "description": "Bedrooms; 0 for 1RK/studio"},
        "locality": {"type": "string", "description": "Area or neighbourhood in Bengaluru"},
        "landmark": {"type": "string"},
        "furnishing": {"type": "string", "enum": ["furnished", "semi", "unfurnished"]},
        "pets_allowed": {"type": "boolean"},
        "tenant_preference": {"type": "string", "enum": ["family", "bachelor", "any"]},
        "posted_by": {"type": "string", "enum": ["owner", "broker", "unknown"]},
        "brokerage_mentioned": {"type": "boolean"},
        "advance_before_visit": {"type": "boolean", "description": "Asks for token/advance money before a visit or agreement"},
        "available_from": {"type": "string"},
        "sqft": {"type": "integer"},
    },
}

PROMPT = ("Extract the facts of this Bengaluru rental post. Only fill a field when the post states it; "
          "leave it out otherwise. Amounts in rupees as plain integers (38k -> 38000, 2 lakh -> 200000).\n\nPOST:\n")


LOOKING = re.compile(r"\b(looking for|in search of|need a|wanted|requirement|anyone has)\b")
# Phrases common in rental scams. Checked in plain code on every paste, whatever the model says.
SCAM = [
    (re.compile(r"\b(token|advance|booking amount)\b.{0,40}\b(gpay|google pay|phonepe|paytm|upi|transfer|pay)\b"
                r"|\b(pay|transfer)\b.{0,30}\b(token|advance)\b", re.I | re.S),
     "Asks for a token or advance by UPI before a visit. Never pay before seeing the home and meeting the owner."),
    (re.compile(r"\b(owner|i am|i'm)\b.{0,20}\b(abroad|out of (the )?country|in (the )?army|posted outside|transferred)\b", re.I),
     "Owner says they're away and can't show the home: a common scam pattern."),
    (re.compile(r"\bkeys?\b.{0,30}\b(courier|deliver|send)", re.I),
     "Offers to courier the keys: a common scam pattern."),
]


def _rent_near_word(text: str) -> Optional[int]:
    """An amount right next to the word 'rent' ("rent 38k", "12000/- rent")."""
    t = text.lower().replace(",", "")
    unit = r"(k|thousand|lakh|lakhs|l)?"
    m = (re.search(rf"\brent\b[^\d]{{0,15}}(\d+(?:\.\d+)?)\s*{unit}\b", t)
         or re.search(rf"(\d+(?:\.\d+)?)\s*{unit}\s*(?:/-)?\s*(?:per month|pm|p\.m\.)?\s*rent\b", t))
    if not m:
        return None
    n, u = float(m.group(1)), (m.group(2) or "")
    val = n * (100000 if u.startswith("l") else 1000 if u in ("k", "thousand") else 1)
    if val < 200:
        val *= 1000
    return int(val) if 3000 <= val <= 1_000_000 else None


def scam_flags(text: str) -> list[str]:
    return [msg for rx, msg in SCAM if rx.search(text)]


def redact(text: str) -> str:
    return EMAIL.sub("[email removed]", PHONE.sub("[number removed]", text))


def extract(text: str) -> tuple[dict, str]:
    """Facts from free text. Gemini Flash when available; the word reader otherwise."""
    clean = redact(text)[:4000]
    try:
        facts = _extract_gemini(clean)
        if facts is not None:
            return facts, "gemini"
    except Exception:
        pass
    ch = read(clean)
    s = ch.set
    facts = {"is_rental_offer": not LOOKING.search(clean.lower())}
    rent = _rent_near_word(clean)
    if rent:
        facts["rent"] = rent
    elif s.get("budget"):
        facts["rent"] = s["budget"]
    if s.get("bhk"):
        facts["bhk"] = s["bhk"][0]
    if s.get("localities"):
        # a listing names its own area first; later names are usually "near X" landmarks
        low_text = clean.lower()
        def first_pos(area: str) -> int:
            names = [area.lower()] + [a for a, c in LOCALITY_ALIASES.items() if c == area]
            hits = [low_text.find(n) for n in names if low_text.find(n) >= 0]
            return min(hits) if hits else 10 ** 6
        facts["locality"] = min(s["localities"], key=first_pos)
    if s.get("furnishing"):
        facts["furnishing"] = s["furnishing"]
    low = clean.lower()
    pets = parse_pets(low) if re.search(r"\bpets?\b", low) else None
    if pets is not None:
        facts["pets_allowed"] = pets
    if re.search(r"\b(only|preferred|prefer)\b.{0,12}\bfamil", low) or re.search(r"\bfamil(y|ies) only\b", low):
        facts["tenant_preference"] = "family"
    elif re.search(r"\bbachelors?\b", low):
        facts["tenant_preference"] = "bachelor"
    if re.search(r"\b(direct owner|owner here|no brokers?|no brokerage|from owner)\b", low):
        facts["posted_by"] = "owner"
    elif re.search(r"\b(brokerage|commission|one month rent as)\b", low):
        facts["brokerage_mentioned"] = True
    m = re.search(r"\bdeposit\b[^\d]{0,12}(\d+(?:\.\d+)?)\s*(k|thousand|lakhs?|l)?\b", low.replace(",", ""))
    if m:
        n, u = float(m.group(1)), (m.group(2) or "")
        dep = n * (100000 if u.startswith("l") else 1000 if u in ("k", "thousand") else 1)
        if dep >= 1000:
            facts["deposit"] = int(dep)
    return facts, "words"


_GEMINI_OFF = False  # set after a billing refusal, so batch reads don't retry it per post


def _extract_gemini(text: str) -> Optional[dict]:
    global _GEMINI_OFF
    from google.genai import types
    from .live import make_client, use_vertex

    if _GEMINI_OFF or not (use_vertex() or os.getenv("GEMINI_API_KEY")):
        return None
    client = make_client(os.getenv("GEMINI_API_KEY"))
    # flash-lite first: fast, and open to free-trial Cloud billing (flash needs a paid account)
    names = [os.getenv("STEPPY_TEXT_MODEL")] if os.getenv("STEPPY_TEXT_MODEL") else \
        ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
    last = None
    for name in names:
        model = name
        if use_vertex() and os.getenv("VERTEX_PROJECT"):
            loc = os.getenv("VERTEX_LOCATION", "asia-south1")
            model = f"projects/{os.environ['VERTEX_PROJECT']}/locations/{loc}/publishers/google/models/{name}"
        try:
            r = client.models.generate_content(
                model=model, contents=PROMPT + text,
                config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=SCHEMA,
                                                   temperature=0))
            data = json.loads(r.text)
            return {k: v for k, v in data.items() if v not in (None, "", "unknown")}
        except Exception as e:  # try the next model
            last = e
    if last is not None and "paid billing account" in str(last):
        _GEMINI_OFF = True
    raise last


def verdict(facts: dict, market: Market, brief: Brief) -> dict:
    """Compare a pasted listing with the market and the brief. Every number comes from data."""
    out: dict = {"facts": facts, "good": [], "watch": [], "flags": [], "brief": []}
    if facts.get("is_rental_offer") is False:
        out["flags"].append("This doesn't look like a home on offer (it may be someone looking, or a sale).")
        return out
    rent, bhk = facts.get("rent"), facts.get("bhk")
    loc = canonical_locality(facts.get("locality", "")) if facts.get("locality") else None
    if not loc and facts.get("landmark"):
        loc = canonical_locality(facts["landmark"])
    out["area"] = loc
    if loc and bhk is not None:
        ask = market.medians.get((loc, bhk))
        paid = market.paid_index.get((loc, bhk))
        if ask:
            out["asking_median"] = ask["median"]
            if rent:
                gap = rent - ask["median"]
                if gap <= -0.35 * ask["median"]:
                    out["flags"].append(f"₹{-gap:,} below what {_bhk(bhk)}s in {loc} usually ask. Unusually cheap: "
                                        "see it in person before paying anything.")
                elif gap < 0:
                    out["good"].append(f"₹{-gap:,} under the usual asking rent for a {_bhk(bhk)} in {loc} "
                                       f"(₹{ask['median']:,}, from {ask['count']} listings)")
                elif gap > 0.08 * ask["median"]:
                    out["watch"].append(f"₹{gap:,} above the usual asking rent for a {_bhk(bhk)} in {loc} "
                                        f"(₹{ask['median']:,})")
                else:
                    out["good"].append(f"in line with the usual asking rent in {loc} (₹{ask['median']:,})")
        if paid and rent and rent > paid["paid_median"]:
            out["watch"].append(f"renters report paying about ₹{paid['paid_median']:,} for a {_bhk(bhk)} in {loc}: "
                                f"room to negotiate ({paid['source']})")
    elif not loc:
        out["watch"].append("I couldn't place the area. Ask for the exact locality.")
    # commute
    if brief.anchor and loc:
        lat, lng = LOCALITIES[loc]
        probe = Listing(id="check", source="paste", source_url=None, rent=rent or 0, bhk=bhk or 0,
                        locality=loc, lat=lat, lng=lng)
        m = commute_minutes(probe, brief)
        if m is not None:
            (out["good"] if m <= 35 else out["watch"]).append(f"about {m} min to {brief.anchor.name} by bike (estimate)")
    # brief fit
    def fit(ok: Optional[bool], label: str):
        out["brief"].append({"label": label, "ok": ok})
    if brief.bhk and bhk is not None:
        fit(bhk in brief.bhk, _bhk(bhk))
    if brief.budget and rent:
        fit(rent <= (brief.budget_cap() or rent), f"₹{rent:,} vs your ₹{brief.budget:,}")
    if brief.pets:
        fit(facts.get("pets_allowed"), "pets allowed" if facts.get("pets_allowed") else
            ("no pets" if facts.get("pets_allowed") is False else "pets not mentioned: ask"))
    if brief.tenant and facts.get("tenant_preference") in ("family", "bachelor"):
        fit(facts["tenant_preference"] == brief.tenant, f"for {facts['tenant_preference']}")
    if brief.localities and loc:
        fit(loc in brief.localities, loc)
    # red flags in the text itself
    if facts.get("advance_before_visit"):
        out["flags"].append("Asks for money before a visit or agreement. Never pay a token before seeing the home.")
    if facts.get("brokerage_mentioned") or facts.get("posted_by") == "broker":
        out["watch"].append("Posted by a broker or mentions brokerage: expect a fee")
    elif facts.get("posted_by") == "owner":
        out["good"].append("posted by the owner")
    dep, months = facts.get("deposit"), None
    if dep and rent:
        months = dep / rent
        if months > 10:
            out["watch"].append(f"deposit is {months:.0f} months' rent (₹{dep:,}), high even for Bengaluru")
    return out


def check(text: str, market: Market, brief: Brief) -> dict:
    facts, how = extract(text)
    v = verdict(facts, market, brief)
    for f in scam_flags(text):
        if f not in v["flags"]:
            v["flags"].append(f)
    if facts.get("advance_before_visit") and any("token" in f for f in v["flags"]):
        v["flags"] = [f for f in v["flags"] if not f.startswith("Asks for money before a visit")]
    v["read_by"] = how
    v["text"] = redact(text)[:600]
    return v
