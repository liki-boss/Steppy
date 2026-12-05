"""Owners list by voice: an owner describes their home, Steppy drafts the listing, prices it
against the market, and publishes it once the owner confirms.

Owner listings are stored in data/owner_listings.json. The contact the owner chooses to share
is shown to a tenant only when they tap "Contact owner".
"""
from __future__ import annotations

import json
import secrets
from datetime import date
from pathlib import Path
from typing import Optional

from .model import Listing
from .places import LOCALITIES, canonical_locality
from .search import Market, _bhk


class OwnerListings:
    def __init__(self, path: Path):
        self.path = path

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def listings(self) -> list[Listing]:
        out = []
        for d in self.all():
            l = Listing.from_dict({k: v for k, v in d.items() if k != "contact"})
            out.append(l)
        return out

    def contact(self, listing_id: str) -> Optional[str]:
        return next((d.get("contact") for d in self.all() if d["id"] == listing_id), None)

    def publish(self, draft: dict, contact: str) -> dict:
        rows = self.all()
        d = dict(draft)
        d["id"] = f"steppy:{secrets.token_hex(4)}"
        d["source"] = "steppy"
        d["source_url"] = None
        d["listed_by"] = "owner"
        d["posted_at"] = date.today().isoformat()
        d["contact"] = contact.strip()[:120]
        rows.append(d)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        return d


def draft_listing(fields: dict, market: Market) -> dict:
    """Turn what the owner said into a listing draft, and price it against the market."""
    loc = canonical_locality(str(fields.get("locality", ""))) if fields.get("locality") else None
    place = fields.get("locality") if fields.get("locality") and not loc else None
    missing = [k for k in ("rent", "bhk", "locality") if fields.get(k) in (None, "")]
    if fields.get("locality") and not loc:
        missing.append("a nearby known area (I couldn't place the locality)")
    draft = {
        "rent": fields.get("rent"), "bhk": fields.get("bhk"), "locality": loc, "place": place,
        "deposit": fields.get("deposit"), "sqft": fields.get("sqft"),
        "furnishing": fields.get("furnishing"),
        "pets": fields.get("pets_allowed"),
        "tenant_pref": fields.get("tenant_preference") if fields.get("tenant_preference") in ("family", "bachelor") else None,
        "amenities": [str(a) for a in (fields.get("amenities") or [])][:10],
    }
    if loc:
        draft["lat"], draft["lng"] = LOCALITIES[loc]
    advice = {}
    if loc and draft["bhk"] is not None:
        ask = market.medians.get((loc, draft["bhk"]))
        paid = market.paid_index.get((loc, draft["bhk"]))
        if ask:
            advice["asking_median"] = ask["median"]
            advice["comparable_listings"] = ask["count"]
            same = [l for l in market.listings if l.locality == loc and l.bhk == draft["bhk"]]
            if draft["rent"]:
                cheaper = sum(1 for l in same if l.rent < draft["rent"])
                advice["position"] = f"{cheaper} of {len(same)} similar {_bhk(draft['bhk'])}s in {loc} ask less"
        if paid:
            advice["renters_report_paying"] = paid["paid_median"]
            advice["paid_source"] = paid["source"]
    title_bhk = _bhk(draft["bhk"]) if draft["bhk"] is not None else "Home"
    draft["title"] = f"{title_bhk} in {loc or place or 'Bengaluru'}"
    return {"draft": draft, "missing": missing, "advice": advice, "ready": not missing}
