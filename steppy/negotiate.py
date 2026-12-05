"""Negotiation coaching for one home, from numbers only.

A broker's edge in a negotiation is knowing the market. Steppy's is the same, but every
number it uses comes from here: what similar homes in the area ask (our listings), what
renters there report paying (Bengaluru Rent Index by bengaluru.rent), how long this home has
been listed, whether the listing itself says "negotiable", and how its deposit compares.

The output is coaching for the tenant, never a claim about the owner: Steppy doesn't talk to
owners, doesn't know their bottom line, and says so. Offers are suggestions with their basis.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date
from typing import Iterable, Optional

from .model import Listing

CAVEAT = ("These are suggestions from listing data, not the owner's position: only the owner can say "
          "what they'll accept. Never pay a token or advance before you've seen the home and the agreement.")


def deposit_norms(listings: Iterable[Listing], min_count: int = 5) -> dict:
    """Median deposit in months of rent, by (locality, BHK) and by ("*", BHK)."""
    by: dict[tuple, list[float]] = defaultdict(list)
    for l in listings:
        if l.deposit and l.rent and 0 < l.deposit / l.rent <= 24:
            m = l.deposit / l.rent
            by[(l.locality, l.bhk)].append(m)
            by[("*", l.bhk)].append(m)
    return {k: round(statistics.median(v), 1) for k, v in by.items() if len(v) >= min_count}


def _down500(x: float) -> int:
    return int(x // 500 * 500)


def _rs(n: int) -> str:
    return f"₹{n:,}"


def coach(market, l: Listing, label: str, portal: str) -> dict:
    ask = l.rent
    bhk = "1RK" if l.bhk == 0 else f"{l.bhk}BHK"
    evidence: list[dict] = []
    signals = 0

    # 1. What similar homes in the area ask
    med = market.medians.get((l.locality, l.bhk))
    if med:
        diff = (ask - med["median"]) / med["median"]
        evidence.append({"fact": f"{bhk}s in {l.locality} usually ask about {_rs(med['median'])} "
                                 f"(median of {med['count']} listings); this one asks {_rs(ask)}, "
                                 f"{abs(diff) * 100:.0f}% {'above' if diff >= 0 else 'below'} that.",
                         "source": "Steppy's listings"})
        if med["count"] >= 5:
            signals += 2 if diff >= 0.15 else 1 if diff >= 0.05 else -1 if diff <= -0.05 else 0

    # 2. What renters report paying
    paid = market.paid_index.get((l.locality, l.bhk))
    if paid and paid.get("paid_median"):
        pm = paid["paid_median"]
        evidence.append({"fact": f"Renters in {l.locality} report paying about {_rs(pm)} for a {bhk} "
                                 f"({paid.get('reports', 'some')} reports in 90 days).",
                         "source": "Bengaluru Rent Index by bengaluru.rent (CC BY 4.0)"})
        if ask >= pm * 1.05:
            signals += 1

    # 3. Cheaper comparable homes on the market right now
    comps = [x for x in market.listings
             if x.id != l.id and x.locality == l.locality and x.bhk == l.bhk
             and (not l.sqft or not x.sqft or abs(x.sqft - l.sqft) <= 0.2 * l.sqft)]
    cheaper = sorted(x.rent for x in comps if x.rent < ask)
    if comps:
        size = " of a similar size" if l.sqft else ""
        evidence.append({"fact": f"{len(cheaper)} of {len(comps)} other {bhk}s{size} in {l.locality} ask less"
                                 + (f"; the lowest asks {_rs(cheaper[0])}." if cheaper else "."),
                         "source": "Steppy's listings"})
        if len(cheaper) >= 3:
            signals += 1

    # 4. Time on the market, and what the listing says
    days = None
    if l.posted_at:
        try:
            days = (market.today - date.fromisoformat(l.posted_at)).days
        except ValueError:
            days = None
    if days is not None and days >= 0:
        evidence.append({"fact": f"Listed {days} days ago on {portal}.", "source": portal})
        if days >= 30:
            signals += 1
    if "negotiable" in (l.mentions or []):
        evidence.append({"fact": "The listing itself says the rent is negotiable.", "source": portal})
        signals += 1

    # Room to negotiate on the rent
    benchmarks = [b for b in ((med or {}).get("median"), (paid or {}).get("paid_median")) if b and b < ask]
    if signals >= 3:
        room, floor_pct = "good", 0.88
    elif signals >= 1:
        room, floor_pct = "some", 0.93
    else:
        room, floor_pct = "little", None
    offer = aim = None
    if floor_pct:
        target = max(min(benchmarks), ask * floor_pct) if benchmarks else ask * floor_pct
        offer = _down500(target)
        aim = _down500((offer + ask) / 2)
        if offer >= ask:
            offer = aim = None
            room = "little"

    # Other levers (only those the data supports)
    levers: list[str] = []
    norm = market.deposit_months.get((l.locality, l.bhk)) or market.deposit_months.get(("*", l.bhk))
    if l.deposit and l.rent:
        months = l.deposit / l.rent
        if norm and months >= norm + 1.5:
            levers.append(f"Deposit: {_rs(l.deposit)} is about {months:.0f} months' rent; similar homes ask about "
                          f"{norm:.0f} months. Ask to bring it down to about {_rs(_down500(norm * l.rent))}.")
    else:
        levers.append("Deposit isn't on the listing: agree it, and what's deducted at move-out, before anything else.")
    maint = (l.details or {}).get("maintenance")
    levers.append(f"Maintenance is listed as {maint}: ask if it can be included in the rent." if maint
                  else "Ask whether maintenance is included in the rent; it can add a few thousand a month.")
    if days is not None and days >= 30:
        levers.append(f"It's been listed {days} days: offering to move in soon is worth something to an owner.")
    levers.append("Offer a longer stay (say two years) in return for the lower rent or a smaller yearly increase.")
    if med and med["count"] >= 5 and ask <= 0.7 * med["median"]:
        levers.insert(0, f"It asks {(med['median'] - ask) / med['median'] * 100:.0f}% less than similar homes here: "
                         "when you visit, check it's the whole flat and matches the listing before paying anything.")
    if l.listed_by == "agent":
        levers.append("It's listed by an agent: ask what the brokerage is before you visit.")

    # A line the tenant can say, built only from the evidence above
    if offer:
        basis = []
        if med and med["median"] < ask:
            basis.append(f"similar {bhk}s here list at about {_rs(med['median'])}")
        if paid and paid.get("paid_median") and paid["paid_median"] < ask:
            basis.append(f"renters here report paying about {_rs(paid['paid_median'])}")
        if days is not None and days >= 30:
            basis.append(f"it's been listed for {days} days")
        say = ("I really like the place. " + (("From what I've seen, " + " and ".join(basis) + ". ") if basis else "")
               + f"Would you consider {_rs(offer)}? I can move in quickly and stay long-term.")
    else:
        say = ("The rent looks fair for the area, so I'd keep the rent as is and ask about the deposit "
               "and maintenance instead.")

    out = {
        "home": label, "asking": ask, "room_to_negotiate": room,
        "evidence": evidence, "levers": levers[:5], "say_to_owner": say, "careful": CAVEAT,
    }
    if offer:
        out["suggested_opening_offer"] = offer
        out["reasonable_to_settle_near"] = aim
    if not med or med["count"] < 5:
        out["thin_data"] = "Few similar listings to compare, so treat these numbers as rough."
    return out
