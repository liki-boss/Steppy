"""Core data shapes: a rental listing and the tenant brief.

The brief is the agent's memory of what the tenant wants. It lives here, in code,
not in the model's context, so a dropped session or a trimmed context loses nothing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

FURNISHING = ("furnished", "semi", "unfurnished")
TENANT = ("family", "bachelor")


@dataclass
class Listing:
    id: str
    source: str                 # "magicbricks" | "99acres" | "housing" | "sample"
    source_url: Optional[str]   # link back to the original listing; None for sample data
    rent: int                   # per month, INR
    bhk: int                    # 0 = 1RK / studio
    locality: str
    city: str = "Bengaluru"
    deposit: Optional[int] = None
    sqft: Optional[int] = None
    furnishing: Optional[str] = None      # one of FURNISHING, or None when the listing doesn't say
    pets: Optional[bool] = None           # True allowed / False not allowed / None not stated
    tenant_pref: Optional[str] = None     # "family" | "bachelor" | None (any / not stated)
    listed_by: Optional[str] = None       # "owner" | "agent" | "builder"
    lat: Optional[float] = None
    lng: Optional[float] = None
    posted_at: Optional[str] = None       # ISO date
    amenities: list[str] = field(default_factory=list)
    title: Optional[str] = None
    also_on: list[str] = field(default_factory=list)  # other portals carrying the same flat
    place: Optional[str] = None           # the listing's own neighbourhood name, when finer than `locality`
    details: dict = field(default_factory=dict)       # portal facts: floor, bathrooms, parking, maintenance…
    mentions: list[str] = field(default_factory=list) # facts.MENTIONS keys the listing's own text states

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "Listing":
        known = {k: d.get(k) for k in Listing.__dataclass_fields__}
        known["amenities"] = list(d.get("amenities") or [])
        known["also_on"] = list(d.get("also_on") or [])
        known["details"] = dict(d.get("details") or {})
        known["mentions"] = list(d.get("mentions") or [])
        return Listing(**known)


@dataclass
class Anchor:
    """A place the tenant measures commute from: an office, a tech park, a landmark."""
    name: str
    lat: float
    lng: float


@dataclass
class Brief:
    """What the tenant wants. Must-haves filter; nice-to-haves only rank."""
    bhk: list[int] = field(default_factory=list)          # must: any of these
    budget: Optional[int] = None                          # target monthly rent
    budget_flexible: bool = False                         # "around 25" = up to +20%
    localities: list[str] = field(default_factory=list)   # must: any of these
    exclude_localities: list[str] = field(default_factory=list)
    anchor: Optional[Anchor] = None                       # office / landmark for commute
    max_commute_min: Optional[int] = None                 # must, when stated
    pets: bool = False                                    # must: pets allowed
    furnishing: Optional[str] = None
    furnishing_must: bool = False                         # False = nice-to-have
    tenant: Optional[str] = None                          # family / bachelor
    owner_only: bool = False
    nice: list[str] = field(default_factory=list)         # free nice-to-haves: "parking", "gym"…

    def budget_cap(self) -> Optional[int]:
        if self.budget is None:
            return None
        return int(round(self.budget * (1.2 if self.budget_flexible else 1.0)))

    def is_empty(self) -> bool:
        return self == Brief()

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    def copy(self) -> "Brief":
        return Brief.from_dict(self.to_dict())

    @staticmethod
    def from_dict(d: dict) -> "Brief":
        d = dict(d)
        a = d.get("anchor")
        d["anchor"] = Anchor(**a) if isinstance(a, dict) else a
        return Brief(**{k: d[k] for k in d if k in Brief.__dataclass_fields__})
