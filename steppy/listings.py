"""Turn scraper output into our listings snapshot.

Normalisers map each Apify actor's fields onto `Listing`. We keep facts and a link
back to the original listing only: no owner names, phone numbers, photos or copied
descriptions are stored. What a description states is kept as short facts (`details`,
`mentions`, see facts.py), never as text.
"""
from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from .facts import details_from_portal, details_from_text, find_mentions
from .model import Listing
from .places import LOCALITIES, canonical_locality, km, nearest_locality


def place_and_area(raw: str, lat: Optional[float], lng: Optional[float]) -> tuple[Optional[str], Optional[str]]:
    """(the listing's own neighbourhood name, the known area it belongs to).

    "Chansandra" at Whitefield's coordinates -> ("Chansandra", "Whitefield").
    Areas we know by name win; otherwise the nearest known area by coordinates.
    """
    raw = (raw or "").strip()
    area = canonical_locality(raw) if raw else None
    if not area:
        area = nearest_locality(lat, lng)
    if not area:
        return (raw or None), (raw or None)
    return (raw if raw and canonical_locality(raw) != area else None), area


def _bhk_from_text(*texts: Optional[str]) -> Optional[int]:
    for t in texts:
        if not t:
            continue
        s = t.lower().replace("-", " ")
        if re.search(r"\b1\s*rk\b|\bstudio\b", s):
            return 0
        m = re.search(r"\b(\d)\s*bhk\b", s)
        if m:
            return int(m.group(1))
    return None

# ---------- field parsing ----------

_FURN = [
    (re.compile(r"\bsemi[\s-]*furnished\b", re.I), "semi"),
    (re.compile(r"\bun[\s-]*furnished\b", re.I), "unfurnished"),
    (re.compile(r"\b(fully[\s-]*)?furnished\b", re.I), "furnished"),
]
_PETS_YES = re.compile(r"\bpets?[\s-]*(allowed|friendly|ok|welcome)\b|\bpet[\s-]*friendly\b", re.I)
_PETS_NO = re.compile(r"\bno[\s-]*pets?\b|\bpets?[\s-]*not[\s-]*allowed\b", re.I)


def parse_furnishing(*texts: Optional[str]) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        for rx, val in _FURN:
            if rx.search(t):
                return val
    return None


def parse_pets(*texts: Optional[str]) -> Optional[bool]:
    blob = " ".join(t for t in texts if t)
    if _PETS_NO.search(blob):
        return False
    if _PETS_YES.search(blob):
        return True
    return None


def parse_tenant(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = value.lower()
    fam, bach = "family" in v, "bachelor" in v
    if fam and not bach:
        return "family"
    if bach and not fam:
        return "bachelor"
    return None  # "all" / both / unknown


def parse_listed_by(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    v = value.lower()
    for k in ("owner", "agent", "builder"):
        if k in v:
            return k
    if "broker" in v or "dealer" in v:
        return "agent"
    return None


def _int(v) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        m = re.search(r"\d[\d,]*", str(v))
        return int(m.group(0).replace(",", "")) if m else None


def _date(v) -> Optional[str]:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def _coord(lat, lng) -> tuple[Optional[float], Optional[float]]:
    try:
        la, ln = float(lat), float(lng)
    except (TypeError, ValueError):
        return None, None
    if not (12.6 < la < 13.4 and 77.3 < ln < 77.9):   # outside Bengaluru, or zeros
        return None, None
    return la, ln


def _fill_coords(listing: Listing) -> Listing:
    if listing.lat is None and listing.locality in LOCALITIES:
        listing.lat, listing.lng = LOCALITIES[listing.locality]
    return listing


# ---------- per-actor normalisers ----------

def from_cliqtomedia(row: dict) -> Optional[Listing]:
    """cliqtomedia/india-property-listings (MagicBricks + 99acres)."""
    if (row.get("listingType") or "rent").lower() != "rent":
        return None
    rent = _int(row.get("price"))
    bhk = _int(row.get("bhk"))
    if bhk is None:
        bhk = _bhk_from_text(row.get("title"), row.get("url"))
    lat, lng = _coord(row.get("latitude"), row.get("longitude"))
    place, loc = place_and_area(row.get("locality") or "", lat, lng)
    if not rent or bhk is None or not loc or not row.get("url"):
        return None
    amen = [str(a) for a in (row.get("amenities") or [])][:20]
    return _fill_coords(Listing(
        id=f"{row.get('site', 'mb')}:{row.get('listingId') or row.get('id')}",
        source=(row.get("site") or "magicbricks").lower(),
        source_url=row["url"],
        rent=rent, bhk=bhk, locality=loc,
        deposit=_int(row.get("deposit")),
        sqft=_int(row.get("carpetAreaSqft") or row.get("areaSqft")),
        furnishing=parse_furnishing(row.get("furnishing"), row.get("title")),
        pets=parse_pets(row.get("description"), " ".join(amen)),
        tenant_pref=parse_tenant(row.get("tenantPreference")),
        listed_by=parse_listed_by(row.get("listedBy")),
        lat=lat, lng=lng,
        posted_at=_date(row.get("postedAt") or row.get("updatedAt")),
        amenities=amen,
        title=row.get("title"),
        place=place,
        details={**details_from_text(row.get("description")), **details_from_portal(row)},
        mentions=find_mentions(row.get("description"), " ".join(amen), row.get("title")),
    ))


def from_housing(row: dict) -> Optional[Listing]:
    """themineworks/housing-com-scraper."""
    if (row.get("listing_type") or "rent").lower() not in ("rent", "rental"):
        return None
    rent = _int(row.get("price"))
    bhk = _int(row.get("bhk"))
    if bhk is None:
        bhk = _bhk_from_text(row.get("listing_url"), row.get("title"))  # the URL slug is the most reliable
    lat, lng = _coord(row.get("latitude"), row.get("longitude"))
    # Housing.com addresses read "Society, Locality": the area is the last part
    address = row.get("address") or ""
    parts = [p.strip() for p in address.split(",") if p.strip() and p.strip().lower() not in ("bangalore", "bengaluru")]
    raw_loc = parts[-1] if parts else ""
    place, loc = place_and_area(raw_loc, lat, lng)
    if not loc and parts:  # e.g. the society name itself is a known area
        place, loc = place_and_area(address, lat, lng)
    if not rent or bhk is None or not loc or not row.get("listing_url"):
        return None
    highlights = [str(a) for a in (row.get("amenities") or [])]
    lid = row.get("listing_id") or row.get("id") or re.sub(r"\W+", "", row["listing_url"])[-24:]
    return _fill_coords(Listing(
        id=f"housing:{lid}",
        source="housing",
        source_url=row["listing_url"],
        rent=rent, bhk=bhk, locality=loc,
        deposit=_int(row.get("deposit")),
        sqft=_int(row.get("area_sqft")),
        furnishing=parse_furnishing(" ".join(highlights), row.get("description"), row.get("title")),
        pets=parse_pets(row.get("description"), " ".join(highlights)),
        tenant_pref=None,
        listed_by="owner" if "owner" in str(row.get("posted_by_type", "")).lower() else None,
        lat=lat, lng=lng,
        posted_at=_date(row.get("posted_on")),
        amenities=[h for h in highlights if not h.lower().startswith(("furnishing", "build up", "built up"))][:20],
        title=row.get("title"),
        place=place,
        details={**details_from_text(row.get("description")),
                 **({"society": parts[0]} if len(parts) > 1 else {})},
        mentions=find_mentions(row.get("description"), " ".join(highlights)),
    ))


# ---------- Facebook public groups (apify/facebook-groups-scraper) ----------
# Safeguards: public groups only (the actor cannot log in); every row is reduced by
# `sanitize_facebook` BEFORE it is saved anywhere, so author names, profile links, comments
# and photos never touch disk; phone numbers and emails are redacted from the text; only whole
# homes on offer become listings, with the facts and a link to the post.

NOT_WHOLE_HOME = re.compile(r"\b(flat ?mates?|room ?mates?|sharing|shared room|replacement|paying guest|\bpg\b|"
                            r"co-?living|bed space|single room|1 room in)\b", re.I)
SEEKING = re.compile(r"\b(looking for|in search of|need (a|an)\b|wanted|requirement|anyone (has|having)|searching for)\b", re.I)


def sanitize_facebook(row: dict) -> Optional[dict]:
    """Keep only what a listing needs: post link, time, group, and redacted text. Nothing about people."""
    from .checker import redact  # local import: checker imports listings
    text = row.get("text") or ""
    ocr = " ".join(str(a.get("ocrText") or "") for a in (row.get("attachments") or []) if isinstance(a, dict))
    url = row.get("url") or row.get("postUrl")
    if not url or not (text or ocr):
        return None
    return {
        "url": url,
        "time": row.get("time"),
        "group": row.get("groupTitle") or row.get("facebookUrl"),
        "text": redact(text)[:3000],
        "image_text": redact(ocr)[:1500],
    }


def from_facebook(row: dict) -> Optional[Listing]:
    """A sanitized post -> a Listing, only if it is a whole home on offer with rent, BHK and area."""
    from .checker import extract
    text = (row.get("text") or "") + ("\n" + row["image_text"] if row.get("image_text") else "")
    if not text.strip() or SEEKING.search(text) or NOT_WHOLE_HOME.search(text):
        return None
    facts, _ = extract(text)
    if facts.get("is_rental_offer") is False:
        return None
    rent, bhk = _int(facts.get("rent")), facts.get("bhk")
    place, loc = place_and_area(str(facts.get("locality") or ""), None, None)
    if not loc and facts.get("landmark"):
        place, loc = place_and_area(str(facts["landmark"]), None, None)
    if not rent or bhk is None or not loc or loc not in LOCALITIES:
        return None
    pid = re.sub(r"\W+", "", row["url"].rstrip("/").split("/")[-1])[-24:] or re.sub(r"\W+", "", row["url"])[-24:]
    return _fill_coords(Listing(
        id=f"facebook:{pid}", source="facebook", source_url=row["url"],
        rent=rent, bhk=int(bhk), locality=loc, place=place,
        deposit=_int(facts.get("deposit")), sqft=_int(facts.get("sqft")),
        furnishing=facts.get("furnishing") if facts.get("furnishing") in ("furnished", "semi", "unfurnished") else None,
        pets=facts.get("pets_allowed"),
        tenant_pref=facts.get("tenant_preference") if facts.get("tenant_preference") in ("family", "bachelor") else None,
        listed_by="owner" if facts.get("posted_by") == "owner" else ("agent" if facts.get("posted_by") == "broker" else None),
        posted_at=_date(row.get("time")),
        title=f"{'1RK' if bhk == 0 else f'{bhk}BHK'} in {place or loc} (Facebook group post)",
        mentions=find_mentions(text),
    ))


NORMALISERS = {"cliqtomedia": from_cliqtomedia, "housing": from_housing, "facebook": from_facebook}


# ---------- dedupe across portals ----------

def dedupe(listings: Iterable[Listing]) -> list[Listing]:
    """Merge the same flat posted on several portals.

    Same locality and BHK, rent within 5%, sqft within 5% (when both known) and,
    when both have coordinates, within 200 m. The cheapest copy is kept; the
    others are recorded in `also_on`.
    """
    buckets: dict[tuple, list[Listing]] = defaultdict(list)
    for l in listings:
        buckets[(l.locality, l.bhk)].append(l)
    out: list[Listing] = []
    for group in buckets.values():
        group.sort(key=lambda l: l.rent)
        kept: list[Listing] = []
        for l in group:
            twin = next((k for k in kept if _same_flat(k, l)), None)
            if twin is None:
                kept.append(l)
            elif l.source != twin.source and l.source not in twin.also_on:
                twin.also_on.append(l.source)
        out.extend(kept)
    return out


def _same_flat(a: Listing, b: Listing) -> bool:
    if a.source == b.source and a.source != "facebook":  # portals: merge across portals only;
        return False                                      # Facebook: the same post is shared in many groups
    if abs(a.rent - b.rent) > 0.05 * max(a.rent, b.rent):
        return False
    if a.sqft and b.sqft and abs(a.sqft - b.sqft) > 0.05 * max(a.sqft, b.sqft):
        return False
    fb = {a.source, b.source} & {"facebook"}
    if fb and a.source != b.source and not (a.sqft and b.sqft):
        return False  # a group post has no exact location: without matching sizes it's not provably the same flat
    if a.source == b.source == "facebook" and a.rent != b.rent:
        return False  # the same post shared in two groups has the same rent
    centre = LOCALITIES.get(a.locality)
    real_a = a.lat is not None and (a.lat, a.lng) != centre
    real_b = b.lat is not None and (b.lat, b.lng) != centre
    if real_a and real_b and km((a.lat, a.lng), (b.lat, b.lng)) > 0.2:
        return False
    return True


# ---------- area medians ----------

def area_medians(listings: Iterable[Listing], min_count: int = 3) -> dict[tuple[str, int], dict]:
    """Median rent by (locality, BHK), from our own listings."""
    rents: dict[tuple[str, int], list[int]] = defaultdict(list)
    for l in listings:
        rents[(l.locality, l.bhk)].append(l.rent)
    return {k: {"median": int(statistics.median(v)), "count": len(v)}
            for k, v in rents.items() if len(v) >= min_count}


# ---------- snapshot I/O ----------

def save_snapshot(listings: list[Listing], path: Path, note: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": note,
        "count": len(listings),
        "listings": [l.to_dict() for l in listings],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def load_snapshot(path: Path) -> tuple[list[Listing], dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    listings = [Listing.from_dict(d) for d in data["listings"]]
    meta = {k: v for k, v in data.items() if k != "listings"}
    return listings, meta


MAX_SNAPSHOT_BYTES = 60_000_000


def download_snapshot(url: str, dest: Path, token: Optional[str] = None, timeout: float = 30) -> bool:
    """Fetch a snapshot kept somewhere private (e.g. a private GitHub repo) and save it to `dest`.

    For api.github.com URLs the token is sent as a bearer token and the file is asked for raw.
    The file is checked (valid JSON with listings, size cap) before it replaces `dest`, so a bad
    download leaves the current snapshot, or the sample data, in place. Returns True on success."""
    import httpx
    headers = {"User-Agent": "steppy"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if "api.github.com" in url:
        headers["Accept"] = "application/vnd.github.raw+json"
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            r = client.get(url, headers=headers)
        if r.status_code != 200 or len(r.content) > MAX_SNAPSHOT_BYTES:
            return False
        data = json.loads(r.content)
        if not isinstance(data, dict) or not isinstance(data.get("listings"), list) or not data["listings"]:
            return False
        [Listing.from_dict(d) for d in data["listings"][:5]]   # the shape we expect
    except Exception:
        return False
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".download")
    tmp.write_bytes(r.content)
    tmp.replace(dest)
    return True
