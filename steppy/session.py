"""One tenant's conversation: the brief, the live count, and the tools Gemini can call.

Gemini decides *when* to call a tool. The tools decide *what is true*. Everything a
tool returns comes from the listings snapshot or fixed code, never from the model.
"""
from __future__ import annotations

from typing import Any, Optional

from .model import Anchor, Brief
from .places import LOCALITIES, WORKPLACES, canonical_locality, norm
from .reader import Changes, apply, read
from .search import Market, _bhk, _furn_label

# Fields the word reader can read. When it read a field this turn, its value stands.
READER_FIELDS = {"bhk", "budget", "budget_flexible", "localities", "exclude_localities", "anchor",
                 "max_commute_min", "pets", "furnishing", "furnishing_must", "tenant", "owner_only"}


class Session:
    def __init__(self, market: Market):
        self.market = market
        self.brief = Brief()
        self.turn_text = ""                 # what the tenant has said since Steppy last finished
        self.turn_read: set[str] = set()    # fields the reader committed this turn
        self.trail: list[int] = [len(market.listings)]
        self.last_ids: list[str] = []       # ids of the homes on screen, best first
        self.role = "tenant"                # or "owner"
        self.owners = None                  # OwnerListings store (owner mode)
        self.commutes = None                # Commutes (Routes API), when a Maps key is set
        self.owner_fields: dict = {}
        self.owner_draft: Optional[dict] = None
        self.owner_qs: dict[str, list[str]] = {}   # listing id -> questions for its owner, in order asked
        self.resume_handle: Optional[str] = None    # Gemini Live session-resumption handle
        self._cache: Optional[tuple] = None         # (brief key, result) of the last search
        self.tool_log: list[tuple] = []             # (tool, args, result), newest last: for audits
        self.sid = ""                               # browser session id (guard log uses a hash of it)
        self.heard_all: list[str] = []              # the tenant's turns (redacted), for the output guard
        self.notes_sent: list[str] = []             # guard notes given to Gemini
        self.turns = 0                              # spoken replies so far (cost cap)
        self.greeted = False                        # Steppy has said hello on this conversation

    # ---------- the homes on screen ----------

    def _search(self, n: int = 3):
        """Search, then give the homes about to be shown real traffic-aware minutes when we can.

        The result is kept until the brief changes: the tool reply and the cards on screen come
        from one search, not two."""
        key = (repr(self.brief), n, id(self.market))
        if self._cache and self._cache[0] == key:
            return self._cache[1]
        res = self.market.search(self.brief, n=n)
        b = self.brief
        if self.commutes is not None and self.commutes.enabled() and b.anchor and res.picks:
            try:
                real = self.commutes.minutes([p.listing for p in res.picks[:n]], b.anchor)
                self.commutes.prefetch([p.listing for p in res.picks[n:10]], b.anchor)
            except Exception:
                real = {}
            for p in res.picks[:n]:
                m = real.get(p.listing.id)
                if m is None:
                    continue
                p.minutes = m
                p.reasons = [r for r in p.reasons if f"to {b.anchor.name} by bike" not in r]
                p.tradeoffs = [t for t in p.tradeoffs if f"to {b.anchor.name} by bike" not in t]
                label = f"{m} min to {b.anchor.name} by bike in morning traffic (Google Maps)"
                from .places import LOCALITIES
                if LOCALITIES.get(p.listing.locality) == (p.listing.lat, p.listing.lng):
                    label += ", from the area's centre"
                (p.tradeoffs if m > 45 else p.reasons).insert(0, label if m <= 45 else "long commute: " + label)
                p.commute_source = "google_maps"
        self._cache = (key, res)
        return res

    # ---------- owners ----------

    def owner_update(self, facts: dict) -> dict:
        from .owners import draft_listing
        for k, v in facts.items():
            if v not in (None, "", []) and k != "is_rental_offer":
                self.owner_fields[k] = v
        result = draft_listing(self.owner_fields, self.market)
        self.owner_draft = result["draft"]
        return result

    def owner_publish(self, contact: str) -> dict:
        if not self.owner_draft or not self.owner_draft.get("rent") or not self.owner_draft.get("locality"):
            return {"published": False, "say": "The listing isn't complete yet."}
        if not contact.strip():
            return {"published": False, "say": "Ask how tenants should reach them first."}
        if self.owners is None:
            return {"published": False, "say": "Listing storage isn't available."}
        d = self.owners.publish(self.owner_draft, contact)
        return {"published": True, "listing_id": d["id"], "title": d["title"]}

    # ---------- live words ----------

    def hear(self, chunk: str) -> dict:
        """A transcript fragment arrived. Returns a provisional state for ghost chips."""
        self.turn_text = (self.turn_text + " " + chunk).strip() if chunk else self.turn_text
        ch = read(self.turn_text)
        preview = apply(self.brief, ch)
        return self.state(preview=preview, provisional=ch.fields() | ({"*"} if ch.reset else set()))

    def commit_words(self) -> Changes:
        """Apply what the words said to the brief (once per turn, before the model's own reading)."""
        ch = read(self.turn_text)
        if ch.reset:
            self.trail = [len(self.market.listings)]
        if not ch.empty():
            self.brief = apply(self.brief, ch)
            self.turn_read |= ch.fields() & READER_FIELDS
            if ch.reset:
                self.turn_read |= READER_FIELDS
            self._mark()
        return ch

    def remember(self, text: str) -> None:
        """Keep the tenant's (redacted) words for the output guard's grounding check."""
        if text:
            self.heard_all = (self.heard_all + [text])[-30:]

    def end_turn(self) -> None:
        self.turn_text = ""
        self.turn_read = set()

    def remove(self, field: str) -> dict:
        """The tenant tapped a chip away."""
        ch = Changes(clear={field})
        self.brief = apply(self.brief, ch)
        self._mark()
        return self.state()

    # ---------- tools Gemini can call ----------

    def update_brief(self, **args) -> dict:
        """Record what the tenant wants, then search. Words read by code win on conflicts."""
        self.commit_words()
        notes = []
        b = self.brief.copy()
        for f in args.get("remove") or []:
            b = apply(b, Changes(clear={_field_alias(f)}))
        for key, value in args.items():
            if key == "remove" or value is None:
                continue
            f = _field_alias(key)
            if f in self.turn_read:
                continue  # the tenant's words already set this; they stand
            if f == "anchor":
                anchor = resolve_place(str(value))
                if anchor:
                    b.anchor = anchor
                else:
                    notes.append(f"I don't know where '{value}' is. Ask which area it's in.")
            elif f in ("localities", "exclude_localities"):
                known, unknown = [], []
                for name in value:
                    c = canonical_locality(str(name))
                    (known if c else unknown).append(c or str(name))
                if unknown:
                    notes.append(f"Not in our area list: {', '.join(unknown)}. Ask for a nearby known area.")
                if f == "localities":
                    b.localities = known
                    b.exclude_localities = [x for x in b.exclude_localities if x not in known]
                else:
                    b.exclude_localities = sorted(set(b.exclude_localities) | set(known))
                    b.localities = [x for x in b.localities if x not in known]
            elif f == "nice":
                b.nice = b.nice + [str(x).lower() for x in value if str(x).lower() not in b.nice]
            elif f in Brief.__dataclass_fields__:
                setattr(b, f, value)
        self.brief = b
        self._mark()
        out = self.search_homes()
        if notes:
            out["notes"] = notes
        return out

    def search_homes(self) -> dict:
        res = self._search(3)
        self.last_ids = [p.listing.id for p in res.picks[:3]]
        out: dict[str, Any] = {
            "count": res.count, "total": res.total,
            "brief": self.describe_brief(),
            "top": [_compact(i + 1, p) for i, p in enumerate(res.picks[:3])],
        }
        if res.count < 3:
            out["ways_out"] = [{"say": o["label"], "homes": o["count"]} for o in self.market.relax(self.brief)]
        if self.brief.localities and len(self.brief.bhk) == 1:
            loc = self.brief.localities[0]
            med = self.market.medians.get((loc, self.brief.bhk[0]))
            if med:
                out["usual_rent"] = {"area": loc, "bhk": _bhk(self.brief.bhk[0]), "median": med["median"],
                                     "from_listings": med["count"]}
            paid = self.market.paid_index.get((loc, self.brief.bhk[0]))
            if paid:
                out["renters_report_paying"] = {"area": loc, "median": paid["paid_median"],
                                                "reports_90d": paid["reports"], "source": paid["source"]}
        return out

    def check_listing(self, text: str) -> dict:
        """The deal checker, against this tenant's brief. Text is redacted and not stored."""
        from .checker import check
        return check(text, self.market, self.brief)

    def relax_brief(self) -> dict:
        return {"ways_out": [{"say": o["label"], "change": o["change"], "homes": o["count"]}
                             for o in self.market.relax(self.brief)]}

    def listing_fact(self, rank: Optional[int] = None, listing_id: Optional[str] = None,
                     field: str = "") -> dict:
        l = self._listing(rank, listing_id)
        if l is None:
            return {"error": "No such home on screen."}
        f = field.lower()
        value: Any
        if f in ("rent", "deposit", "sqft", "locality", "bhk", "posted_at", "listed_by", "source"):
            value = getattr(l, f)
        elif f.startswith("furnish"):
            value = _furn_label(l.furnishing) if l.furnishing else None
        elif f.startswith("pet"):
            value = {True: "pets allowed", False: "no pets"}.get(l.pets)
        elif f in ("tenant", "tenant_pref", "family", "bachelor"):
            value = l.tenant_pref
        elif f in ("amenities", "parking", "gym", "lift", "pool", "balcony", "power backup"):
            hits = l.amenities if f == "amenities" else [a for a in l.amenities if f in a.lower()]
            value = hits or None
        elif f in ("commute", "distance", "minutes"):
            from .search import commute_minutes
            m = commute_minutes(l, self.brief)
            value = f"about {m} min by bike to {self.brief.anchor.name} (estimate)" if m else None
        else:
            value = None
        if value in (None, [], ""):
            # Not a field of its own: what the listing states elsewhere, else a question for the owner
            r = self.ask_about_home(rank=rank, listing_id=listing_id, question=field)
            if r.get("listing_says"):
                return {"home": _label(l), "field": field, "value": r["listing_says"], "source": l.source}
            return {"home": _label(l), "field": field, "value": "not listed",
                    "added_for_owner": r.get("not_on_listing", []),
                    "say": "The listing doesn't say. It's on their questions for the owner; don't guess."}
        return {"home": _label(l), "field": field, "value": value, "source": l.source}

    # ---------- questions the listing can't answer go to the owner ----------

    def ask_about_home(self, rank: Optional[int] = None, question: str = "",
                       listing_id: Optional[str] = None) -> dict:
        """Answer a question about a home from the listing's own facts. Whatever the listing
        doesn't say goes on the tenant's list of questions for the owner. Nothing is guessed."""
        from .facts import answer_from_listing, owner_question, topics_for
        l = self._listing(rank, listing_id)
        if l is None:
            return {"error": "No such home on screen."}
        portal = portal_name(l.source)
        says, added = [], []
        topics = topics_for(question)
        for t in topics:
            facts = answer_from_listing(l, t, lambda n: f"₹{n:,}")
            if facts:
                says.extend(facts)
            else:
                added.append(self._add_owner_q(l.id, owner_question(t)))
        if not topics:
            q = question.strip().rstrip("?.").strip()
            if q:
                added.append(self._add_owner_q(l.id, q[0].upper() + q[1:] + "?"))
        out: dict[str, Any] = {"home": _label(l), "portal": portal}
        if says:
            out["listing_says"] = says
        if added:
            out["not_on_listing"] = added
            out["owner_questions_so_far"] = len(self.owner_qs.get(l.id, []))
        out["say"] = (("Say what the listing says, as the listing's claim. " if says else "")
                      + ("For the rest: the listing doesn't say; you've added it to their questions for the owner. "
                         "Don't guess." if added else ""))
        if "negotiable" in topics:
            out["say"] += " For rent negotiation numbers, call negotiate."
        return out

    def owner_questions(self, rank: Optional[int] = None, listing_id: Optional[str] = None) -> dict:
        """The questions to ask this home's owner before visiting: the tenant's own unanswered
        questions first, then the usual checks the listing leaves open. With how to reach them."""
        from .facts import owner_question
        l = self._listing(rank, listing_id)
        if l is None:
            return {"error": "No such home on screen."}
        qs = list(self.owner_qs.get(l.id, []))
        det, ments = l.details or {}, set(l.mentions or [])
        checks = []
        if not l.deposit:
            checks.append(owner_question("deposit"))
        if "maintenance" not in det:
            checks.append(owner_question("maintenance"))
        if "available_from" not in det and "ready_to_move" not in ments:
            checks.append(owner_question("move_in"))
        checks.append(owner_question("agreement"))
        if l.listed_by == "agent" and "no_brokerage" not in ments:
            checks.append(owner_question("brokerage"))
        if self.brief.pets and l.pets is None:
            checks.append(owner_question("pets"))
        if self.brief.tenant == "bachelor" and l.tenant_pref is None and not ments & {"bachelors_ok", "family_only"}:
            checks.append(owner_question("tenant"))
        if "water_supply" not in det and not ments & {"water_24x7", "cauvery_water", "borewell"}:
            checks.append(owner_question("water"))
        if "parking" in self.brief.nice and "parking" not in det and not ments & {"car_parking", "bike_parking"}:
            checks.append(owner_question("parking"))
        for q in checks:
            if q not in qs:
                qs.append(q)
        qs = qs[:8]
        portal = portal_name(l.source)
        if l.source == "steppy":
            reach = "The owner listed it on Steppy: tap Contact owner on the card to see the contact they chose to share."
        elif l.source == "facebook":
            reach = "Open the Facebook group post and reply or message the person who posted it."
        else:
            reach = f"Open the listing on {portal} and use its contact button; {portal} shares the owner's or agent's number."
        lines = "\n".join(f"{i}. {q}" for i, q in enumerate(qs, 1))
        message = (f"Hi, I saw your {_label(l)} on {portal}. I'm interested. A few questions before I visit:\n"
                   f"{lines}\nThank you!")
        return {"home": _label(l), "rank": rank, "listing_id": l.id, "portal": portal, "how_to_reach": reach,
                "questions": qs, "asked_by_tenant": len(self.owner_qs.get(l.id, [])), "message": message,
                "say": "Tell them how many questions are ready and how to reach the owner. Don't read them all out "
                       "unless asked; they're on screen with a copy button."}

    def negotiate(self, rank: Optional[int] = None, listing_id: Optional[str] = None) -> dict:
        """How much room there is on this home's rent, from market numbers only."""
        from .negotiate import coach
        l = self._listing(rank, listing_id)
        if l is None:
            return {"error": "No such home on screen."}
        return coach(self.market, l, _label(l), portal_name(l.source))

    def _add_owner_q(self, lid: str, q: str) -> str:
        qs = self.owner_qs.setdefault(lid, [])
        if q not in qs:
            qs.append(q)
        return q

    def compare_homes(self, ranks: list[int]) -> dict:
        rows = []
        for r in ranks[:3]:
            l = self._listing(r, None)
            if l:
                p = self.market._score(l, self.brief)
                rows.append(_compact(r, p))
        return {"homes": rows}

    def area_market(self, locality: str, bhk: Optional[int] = None) -> dict:
        loc = canonical_locality(locality)
        if not loc:
            return {"error": f"Not in our area list: {locality}."}
        return self.market.area_market(loc, bhk)

    def open_listing(self, rank: int) -> dict:
        l = self._listing(rank, None)
        if l is None:
            return {"error": "No such home on screen."}
        if not l.source_url:
            return {"home": _label(l), "opened": False, "say": "This is sample data, there is no real listing to open."}
        return {"home": _label(l), "opened": True, "portal": l.source}

    # ---------- what the page shows ----------

    def state(self, preview: Optional[Brief] = None, provisional: set = frozenset()) -> dict:
        b = preview or self.brief
        return {
            "type": "state",
            "count": self.market.count(b),
            "total": len(self.market.listings),
            "chips": chips(b, provisional if preview else set()),
            "trail": self.trail[-6:],
            "provisional": bool(preview and provisional),
        }

    def picks_event(self) -> dict:
        res = self._search(3)
        return {"type": "picks", "homes": [p.to_dict() for p in res.picks[:3]],
                "ways_out": self.market.relax(self.brief) if res.count < 3 else []}

    def describe_brief(self) -> list[str]:
        return [c["label"] + ("" if c["kind"] == "must" else " (nice to have)") for c in chips(self.brief)]

    # ---------- helpers ----------

    def _mark(self) -> None:
        c = self.market.count(self.brief)
        if not self.trail or self.trail[-1] != c:
            self.trail.append(c)

    def _listing(self, rank: Optional[int], listing_id: Optional[str]):
        if listing_id and listing_id in self.market.by_id:
            return self.market.by_id[listing_id]
        try:
            rank = int(rank) if rank is not None else None
        except (TypeError, ValueError):
            return None
        if rank and 1 <= rank <= len(self.last_ids):
            return self.market.by_id.get(self.last_ids[rank - 1])
        return None

    def recap(self) -> str:
        """What a fresh Gemini session needs to carry on: the brief, the homes on screen, open questions."""
        parts = []
        if not self.brief.is_empty():
            parts.append("The tenant's brief: " + "; ".join(self.describe_brief()) + ".")
        homes = [f"{i}. {_label(self.market.by_id[x])}" for i, x in enumerate(self.last_ids, 1) if x in self.market.by_id]
        if homes:
            parts.append("Homes on screen: " + " ".join(homes) + ".")
        n = sum(len(v) for v in self.owner_qs.values())
        if n:
            parts.append(f"{n} question{'s are' if n != 1 else ' is'} noted for owners.")
        return " ".join(parts)


# ---------- module helpers ----------

def resolve_place(name: str) -> Optional[Anchor]:
    n = norm(name)
    for wname, (lat, lng, aliases) in WORKPLACES.items():
        if n == norm(wname) or any(a == n or a in n for a in aliases):
            return Anchor(wname, lat, lng)
    loc = canonical_locality(name)
    if loc:
        lat, lng = LOCALITIES[loc]
        return Anchor(loc, lat, lng)
    return None


_ALIASES = {"workplace": "anchor", "office": "anchor", "nice_to_have": "nice", "near": "anchor",
            "areas": "localities", "area": "localities", "furnished": "furnishing"}


def _field_alias(name: str) -> str:
    return _ALIASES.get(name, name)


def portal_name(source: str) -> str:
    return {"housing": "Housing.com", "magicbricks": "MagicBricks", "99acres": "99acres",
            "facebook": "a Facebook group", "steppy": "Steppy", "sample": "sample data"}.get(source, source)


def _label(l) -> str:
    where = f"{l.place}, {l.locality}" if l.place and l.place != l.locality else l.locality
    return f"{_bhk(l.bhk)} in {where}, ₹{l.rent:,}"


def _compact(rank: int, p) -> dict:
    l = p.listing
    return {"rank": rank, "id": l.id, "home": _label(l), "minutes_by_bike": p.minutes,
            "reasons": p.reasons, "tradeoffs": p.tradeoffs, "portal": l.source,
            "sample_data": l.source == "sample"}


def chips(b: Brief, provisional: set = frozenset()) -> list[dict]:
    out = []

    def chip(field, label, kind="must"):
        out.append({"field": field, "label": label, "kind": kind,
                    "provisional": field in provisional or "*" in provisional})

    if b.anchor:
        chip("anchor", f"Near {b.anchor.name}" + (f", ≤ {b.max_commute_min} min" if b.max_commute_min else ""),
             "must" if b.max_commute_min else "nice")
    if b.localities:
        chip("localities", " or ".join(b.localities))
    if b.exclude_localities:
        chip("exclude_localities", "Not " + ", ".join(b.exclude_localities))
    if b.bhk:
        chip("bhk", " or ".join(_bhk(x) for x in b.bhk))
    if b.budget:
        chip("budget", (f"Around ₹{b.budget:,}" if b.budget_flexible else f"Up to ₹{b.budget:,}"))
    if b.pets:
        chip("pets", "Pets OK")
    if b.furnishing:
        chip("furnishing", _furn_label(b.furnishing) + ("" if b.furnishing_must else ", if possible"),
             "must" if b.furnishing_must else "nice")
    if b.tenant:
        chip("tenant", "Family" if b.tenant == "family" else "Bachelor-friendly")
    if b.owner_only:
        chip("owner_only", "Owners only")
    for n in b.nice:
        chip("nice", n.capitalize(), "nice")
    return out
