"""Search, ranking and relax: fixed code, so every answer can be explained and tested.

Rules:
- Every must-have in the brief is a hard filter. A home that breaks one never appears.
- Nice-to-haves only change the order.
- A listing that doesn't state something a must-have needs (pets, furnishing) is left
  out, and `relax` can offer it back explicitly ("8 more don't say; ask the owner").
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Optional

from .facts import card_facts
from .listings import area_medians
from .model import Brief, Listing
from .negotiate import deposit_norms
from .places import LOCALITIES, km, nearby_localities

ROAD_FACTOR = 1.35          # straight line -> road distance in Bengaluru, roughly
SPEED_KMH = {"bike": 20.0, "car": 16.0}
WEIGHTS = {"commute": 0.35, "budget": 0.25, "nice": 0.20, "value": 0.10, "fresh": 0.10}


def commute_minutes(l: Listing, brief: Brief, mode: str = "bike") -> Optional[int]:
    """Estimated door-to-door minutes from a straight-line distance. An estimate, and labelled as one."""
    if not brief.anchor or l.lat is None:
        return None
    d = km((l.lat, l.lng), (brief.anchor.lat, brief.anchor.lng)) * ROAD_FACTOR
    return max(3, int(round(d / SPEED_KMH[mode] * 60 + 4)))


@dataclass
class Pick:
    listing: Listing
    score: float
    minutes: Optional[int]
    median: Optional[int]
    reasons: list[str] = field(default_factory=list)
    tradeoffs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        l = self.listing
        return {
            "id": l.id, "rent": l.rent, "bhk": l.bhk, "locality": l.locality, "place": l.place,
            "furnishing": l.furnishing,
            "deposit": l.deposit, "sqft": l.sqft, "pets": l.pets, "listed_by": l.listed_by,
            "source": l.source, "source_url": l.source_url, "also_on": l.also_on, "posted_at": l.posted_at,
            "minutes": self.minutes, "area_median": self.median,
            "commute_source": getattr(self, "commute_source", "estimate"),
            "contact_on_steppy": l.source == "steppy",
            "reasons": self.reasons, "tradeoffs": self.tradeoffs, "score": round(self.score, 3),
            "listing_says": card_facts(l),
        }


@dataclass
class Result:
    count: int
    total: int
    picks: list[Pick]

    def to_dict(self, n: int = 3) -> dict:
        return {"count": self.count, "total": self.total, "picks": [p.to_dict() for p in self.picks[:n]]}


class Market:
    """The listings snapshot plus what we computed from it."""

    def __init__(self, listings: Iterable[Listing], today: Optional[date] = None,
                 paid_index: Optional[dict] = None):
        self.listings = list(listings)
        self.by_id = {l.id: l for l in self.listings}
        self.medians = area_medians(self.listings)          # asking rents, from listings
        self.deposit_months = deposit_norms(self.listings)  # usual deposit, in months of rent
        self.paid_index = paid_index or {}                  # reported paid rents (bengaluru.rent)
        self.today = today or date.today()

    # ---------- filtering ----------

    def fails(self, l: Listing, b: Brief, skip: frozenset = frozenset()) -> Optional[str]:
        """The first must-have this listing breaks, or None if it passes them all."""
        if "bhk" not in skip and b.bhk and l.bhk not in b.bhk:
            return "bhk"
        cap = b.budget_cap()
        if "budget" not in skip and cap is not None and l.rent > cap:
            return "budget"
        if "localities" not in skip and b.localities and l.locality not in b.localities:
            return "localities"
        if l.locality in b.exclude_localities:
            return "exclude"
        if "pets" not in skip and b.pets and l.pets is not True:
            return "pets"
        if "furnishing" not in skip and b.furnishing and b.furnishing_must and l.furnishing != b.furnishing:
            return "furnishing"
        if "tenant" not in skip and b.tenant and l.tenant_pref and l.tenant_pref != b.tenant:
            return "tenant"
        if "owner_only" not in skip and b.owner_only and l.listed_by != "owner":
            return "owner_only"
        if "commute" not in skip and b.max_commute_min and b.anchor:
            m = commute_minutes(l, b)
            if m is None or m > b.max_commute_min:
                return "commute"
        return None

    def matching(self, b: Brief, skip: frozenset = frozenset()) -> list[Listing]:
        return [l for l in self.listings if self.fails(l, b, skip) is None]

    def count(self, b: Brief, skip: frozenset = frozenset()) -> int:
        return sum(1 for l in self.listings if self.fails(l, b, skip) is None)

    # ---------- ranking ----------

    def search(self, b: Brief, n: int = 3) -> Result:
        found = self.matching(b)
        picks = sorted((self._score(l, b) for l in found), key=lambda p: -p.score)
        return Result(count=len(found), total=len(self.listings), picks=picks[: max(n, 10)])

    def _score(self, l: Listing, b: Brief) -> Pick:
        minutes = commute_minutes(l, b)
        med = self.medians.get((l.locality, l.bhk), {}).get("median")
        reasons, trade = [], []

        commute = 0.5
        if minutes is not None:
            commute = max(0.0, 1.0 - minutes / 60.0)
            if minutes > 45:
                trade.append(f"long commute: about {minutes} min to {b.anchor.name} by bike")
            else:
                reasons.append(f"about {minutes} min to {b.anchor.name} by bike")

        budget = 0.5
        if b.budget:
            if l.rent <= b.budget:
                budget = 1.0 - 0.3 * (b.budget - l.rent) / b.budget   # under budget is good, far under is fine too
            else:
                over = l.rent - b.budget
                budget = max(0.0, 1.0 - over / (0.2 * b.budget))
                trade.append(f"₹{over:,} over your {_k(b.budget)}")

        wants = list(b.nice)
        if b.furnishing and not b.furnishing_must:
            wants.append(f"furnishing:{b.furnishing}")
        met = 0
        for w in wants:
            if w.startswith("furnishing:"):
                ok = l.furnishing == w.split(":", 1)[1]
                label = _furn_label(w.split(":", 1)[1])
            else:
                ok = any(w.lower() in a.lower() for a in l.amenities)
                label = w
            if ok:
                met += 1
                reasons.append(label)
            else:
                trade.append(f"no {label}" if not w.startswith("furnishing:") else f"not {label.lower()}")
        nice = met / len(wants) if wants else 0.5

        value = 0.5
        if med:
            gap = (med - l.rent) / med
            value = min(1.0, max(0.0, 0.5 + gap / 0.6))
            if gap >= 0.06:
                reasons.append(f"₹{med - l.rent:,} under the usual {_bhk(l.bhk)} rent in {l.locality}")
            elif gap <= -0.08:
                trade.append(f"₹{l.rent - med:,} above the usual {_bhk(l.bhk)} rent in {l.locality}")

        fresh = 0.5
        if l.posted_at:
            days = (self.today - date.fromisoformat(l.posted_at)).days
            fresh = max(0.0, 1.0 - min(max(days, 0), 60) / 60.0)
            if days <= 7:
                reasons.append("posted this week" if days > 1 else "posted in the last day")
            elif days >= 45:
                trade.append(f"listed {days} days ago, may be taken")

        if b.pets and l.pets:
            reasons.append("pets allowed")
        if l.listed_by == "owner":
            reasons.append("listed by the owner")
        if l.also_on:
            reasons.append(f"also on {', '.join(l.also_on)}")

        score = (WEIGHTS["commute"] * commute + WEIGHTS["budget"] * budget + WEIGHTS["nice"] * nice
                 + WEIGHTS["value"] * value + WEIGHTS["fresh"] * fresh)
        return Pick(listing=l, score=score, minutes=minutes, median=med, reasons=reasons, tradeoffs=trade)

    # ---------- relax: never a dead end ----------

    def relax(self, b: Brief, limit: int = 3) -> list[dict]:
        """Single changes to the brief that bring homes back, best first."""
        options: list[dict] = []
        current = self.count(b)

        def add(label: str, change: dict, brief: Brief):
            c = self.count(brief)
            if c > current:  # a way out must bring back more homes than are on screen now
                options.append({"label": label, "change": change, "count": c})

        if b.budget and b.localities and len(b.bhk) == 1:
            # "1BHKs in HSR usually cost ₹26,000": offer the area's usual rent
            for loc in b.localities[:2]:
                med = self.medians.get((loc, b.bhk[0]), {}).get("median")
                if med and med > b.budget:
                    nb = b.copy()
                    nb.budget = int(round(med / 1000.0) * 1000)
                    nb.budget_flexible = False
                    add(f"go up to ₹{nb.budget:,}, the usual {_bhk(b.bhk[0])} rent in {loc}", {"budget": nb.budget}, nb)
        if b.budget:
            cap = b.budget_cap()  # "around 35k" already reaches 42k: step up from there
            for pct in (0.10, 0.20, 0.35):
                nb = b.copy()
                nb.budget = int(round(cap * (1 + pct) / 1000.0) * 1000)
                nb.budget_flexible = False
                add(f"go up to ₹{nb.budget:,}", {"budget": nb.budget}, nb)
                if options and options[-1]["change"].get("budget") == nb.budget:
                    break
        for loc in b.localities[:2]:
            for near in nearby_localities(loc):
                if near in b.localities or near in b.exclude_localities:
                    continue
                nb = b.copy()
                nb.localities = [near]
                d = km(LOCALITIES[loc], LOCALITIES[near]) * ROAD_FACTOR
                add(f"look in {near} ({int(round(d / SPEED_KMH['bike'] * 60 + 4))} min from {loc})",
                    {"localities": [near]}, nb)
        if b.localities:
            nb = b.copy(); nb.localities = []
            add("any area", {"localities": []}, nb)
        if b.furnishing and b.furnishing_must:
            nb = b.copy(); nb.furnishing_must = False
            add(f"make {_furn_label(b.furnishing).lower()} a nice-to-have", {"furnishing_must": False}, nb)
        if b.pets:
            unknown = self.count(b, frozenset({"pets"})) - current
            if unknown > 0:
                options.append({"label": "include homes that don't mention pets (ask the owner)",
                                "change": {"pets": False}, "count": self.count(b, frozenset({"pets"}))})
        if b.owner_only:
            nb = b.copy(); nb.owner_only = False
            add("include broker listings", {"owner_only": False}, nb)
        if b.max_commute_min:
            nb = b.copy(); nb.max_commute_min = b.max_commute_min + 10
            add(f"allow a {nb.max_commute_min}-minute commute", {"max_commute_min": nb.max_commute_min}, nb)
        if b.bhk:
            for alt in sorted({x + d for x in b.bhk for d in (-1, 1)} - set(b.bhk)):
                if 0 <= alt <= 4:
                    nb = b.copy(); nb.bhk = [alt]
                    add(f"consider a {_bhk(alt)}", {"bhk": [alt]}, nb)
        # Prefer the smallest change (a nearby area, a budget step) over a big one ("any area")
        def size(o):
            c = o["change"]
            if "localities" in c:
                return 3 if c["localities"] == [] else 0
            if "budget" in c:
                return 0
            if "bhk" in c:
                return 2
            return 1
        seen, ranked = set(), []
        for o in sorted(options, key=lambda o: (size(o), -min(o["count"], 15), len(o["label"]))):
            key = tuple(sorted(o["change"]))
            if key in seen:
                continue
            seen.add(key)
            ranked.append(o)
        return ranked[:limit]

    # ---------- market facts ----------

    def area_market(self, locality: str, bhk: Optional[int] = None) -> dict:
        rows = {k: v for k, v in self.medians.items() if k[0] == locality and (bhk is None or k[1] == bhk)}
        out = {"locality": locality, "asking_by_bhk": {_bhk(k[1]): v for k, v in sorted(rows.items())}}
        paid = {_bhk(k[1]): v for k, v in sorted(self.paid_index.items())
                if k[0] == locality and (bhk is None or k[1] == bhk)}
        if paid:
            out["renters_report_paying"] = paid
        if bhk is not None and (locality, bhk) in self.medians:
            mine = self.medians[(locality, bhk)]["median"]
            cheaper = []
            for near in nearby_localities(locality, within_km=5.5):
                m = self.medians.get((near, bhk))
                if m and m["median"] < mine * 0.92:
                    cheaper.append({"locality": near, "median": m["median"], "count": m["count"]})
            out["cheaper_nearby"] = sorted(cheaper, key=lambda x: x["median"])[:3]
        return out


def _k(n: int) -> str:
    return f"₹{n:,}"


def _bhk(n: int) -> str:
    return "1RK" if n == 0 else f"{n}BHK"


def _furn_label(f: str) -> str:
    return {"furnished": "Furnished", "semi": "Semi-furnished", "unfurnished": "Unfurnished"}.get(f, f)
