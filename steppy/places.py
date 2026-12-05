"""Bengaluru places the word reader knows: localities and workplaces.

Coordinates are approximate centre points (good to about a kilometre). They are used
for straight-line commute estimates and for "nearby area" suggestions, never shown
to the tenant as an address.
"""
from __future__ import annotations

import math
import re

# name -> (lat, lng)
LOCALITIES: dict[str, tuple[float, float]] = {
    "Koramangala": (12.9352, 77.6245),
    "HSR Layout": (12.9116, 77.6474),
    "BTM Layout": (12.9166, 77.6101),
    "Indiranagar": (12.9719, 77.6412),
    "Domlur": (12.9610, 77.6387),
    "Ulsoor": (12.9811, 77.6200),
    "Whitefield": (12.9698, 77.7500),
    "Marathahalli": (12.9569, 77.7011),
    "Bellandur": (12.9304, 77.6784),
    "Sarjapur Road": (12.9010, 77.6860),
    "Kadubeesanahalli": (12.9389, 77.6970),
    "Agara": (12.9237, 77.6450),
    "Brookefield": (12.9667, 77.7166),
    "Kundalahalli": (12.9640, 77.7150),
    "Mahadevapura": (12.9886, 77.6895),
    "Hoodi": (12.9915, 77.7160),
    "KR Puram": (13.0012, 77.6960),
    "Varthur": (12.9406, 77.7470),
    "Panathur": (12.9372, 77.7123),
    "Electronic City": (12.8452, 77.6602),
    "Bommanahalli": (12.9089, 77.6239),
    "Begur": (12.8789, 77.6247),
    "Hulimavu": (12.8775, 77.6060),
    "Bannerghatta Road": (12.8890, 77.5970),
    "Jayanagar": (12.9250, 77.5938),
    "JP Nagar": (12.9063, 77.5857),
    "Banashankari": (12.9255, 77.5468),
    "Basavanagudi": (12.9422, 77.5752),
    "Malleshwaram": (13.0035, 77.5709),
    "Rajajinagar": (12.9910, 77.5520),
    "Hebbal": (13.0358, 77.5970),
    "Yelahanka": (13.1007, 77.5963),
    "RT Nagar": (13.0213, 77.5959),
    "HBR Layout": (13.0335, 77.6325),
    "Kalyan Nagar": (13.0221, 77.6403),
    "Hennur": (13.0400, 77.6400),
    "Thanisandra": (13.0560, 77.6340),
    "Frazer Town": (12.9980, 77.6150),
    # west, south-west, north and centre
    "Nagarbhavi": (12.9606, 77.5096),
    "Vijayanagar": (12.9719, 77.5350),
    "Basaveshwaranagar": (12.9930, 77.5390),
    "RR Nagar": (12.9274, 77.5155),
    "Kengeri": (12.9145, 77.4870),
    "Uttarahalli": (12.9050, 77.5450),
    "Kanakapura Road": (12.8890, 77.5600),
    "Yeshwanthpur": (13.0280, 77.5400),
    "Jalahalli": (13.0460, 77.5480),
    "Vidyaranyapura": (13.0770, 77.5590),
    "Sahakar Nagar": (13.0620, 77.5880),
    "Richmond Town": (12.9620, 77.5990),
    "Shivajinagar": (12.9857, 77.6057),
    "CV Raman Nagar": (12.9855, 77.6634),
}

# Spoken / typed variants -> canonical locality
LOCALITY_ALIASES: dict[str, str] = {
    "hsr": "HSR Layout", "hsr layout": "HSR Layout",
    "btm": "BTM Layout", "btm layout": "BTM Layout",
    "kora": "Koramangala", "koramangla": "Koramangala",
    "indira nagar": "Indiranagar",
    "halasuru": "Ulsoor",
    "marathalli": "Marathahalli", "marthahalli": "Marathahalli",
    "sarjapur": "Sarjapur Road", "sarjapura": "Sarjapur Road",
    "kadubeesanahalli": "Kadubeesanahalli", "kadubisanahalli": "Kadubeesanahalli",
    "e city": "Electronic City", "ecity": "Electronic City", "electronics city": "Electronic City",
    "k r puram": "KR Puram", "kr puram": "KR Puram", "krishnarajapuram": "KR Puram",
    "jp nagar": "JP Nagar", "j p nagar": "JP Nagar",
    "rt nagar": "RT Nagar", "r t nagar": "RT Nagar",
    "hbr": "HBR Layout", "hbr layout": "HBR Layout",
    "kalyan nagar": "Kalyan Nagar", "kalyananagar": "Kalyan Nagar",
    "bannerghatta": "Bannerghatta Road", "bg road": "Bannerghatta Road",
    "frazer town": "Frazer Town", "fraser town": "Frazer Town",
    "rr nagar": "RR Nagar", "r r nagar": "RR Nagar", "rajarajeshwari nagar": "RR Nagar",
    "basaveshwara nagar": "Basaveshwaranagar", "basaveshwar nagar": "Basaveshwaranagar",
    "yeshwantpur": "Yeshwanthpur", "yeswanthpur": "Yeshwanthpur",
    "vijaynagar": "Vijayanagar", "vijay nagar": "Vijayanagar",
    "sahakarnagar": "Sahakar Nagar", "cv raman nagar": "CV Raman Nagar", "c v raman nagar": "CV Raman Nagar",
    "lavelle road": "Richmond Town", "richmond road": "Richmond Town",
}

# Workplaces / landmarks people commute to. name -> (lat, lng, aliases)
WORKPLACES: dict[str, tuple[float, float, tuple[str, ...]]] = {
    "Embassy Tech Village": (12.9298, 77.6903, ("embassy tech village", "etv", "embassy techvillage")),
    "Manyata Tech Park": (13.0451, 77.6208, ("manyata", "manyata tech park", "manyata embassy")),
    "ITPL": (12.9858, 77.7368, ("itpl", "international tech park")),
    "Bagmane Tech Park": (12.9797, 77.6615, ("bagmane", "bagmane tech park")),
    "RMZ Ecoworld": (12.9256, 77.6847, ("ecoworld", "eco world", "rmz ecoworld")),
    "Prestige Tech Park": (12.9405, 77.6964, ("prestige tech park",)),
    "Electronic City Phase 1": (12.8452, 77.6602, ("electronic city phase 1", "infosys electronic city")),
    "Global Village Tech Park": (12.9180, 77.4990, ("global village",)),
    "Embassy Golf Links": (12.9517, 77.6431, ("golf links", "embassy golf links", "egl")),
    "Silk Board": (12.9177, 77.6238, ("silk board",)),
    "MG Road": (12.9756, 77.6050, ("mg road", "m g road")),
}


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower()).strip()


def canonical_locality(name: str) -> str | None:
    """Map a spoken/typed/scraped area name to a known locality, or None."""
    n = norm(name)
    if not n:
        return None
    if n in LOCALITY_ALIASES:
        return LOCALITY_ALIASES[n]
    for canon in LOCALITIES:
        if norm(canon) == n:
            return canon
    # scraped strings like "Sarjapur-Attibele Road" or "Whitefield Main Road"
    for alias, canon in sorted(LOCALITY_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(alias)}\b", n):
            return canon
    for canon in sorted(LOCALITIES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(norm(canon))}\b", n):
            return canon
    return None


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Straight-line distance in km."""
    lat1, lng1 = map(math.radians, a)
    lat2, lng2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def nearest_locality(lat: float | None, lng: float | None, within_km: float = 3.5) -> str | None:
    """The known area a point belongs to, e.g. Chansandra -> Whitefield. None if nothing is close."""
    if lat is None or lng is None:
        return None
    d, name = min((km((lat, lng), xy), n) for n, xy in LOCALITIES.items())
    return name if d <= within_km else None


def nearby_localities(name: str, within_km: float = 4.5) -> list[str]:
    c = LOCALITIES.get(name)
    if not c:
        return []
    out = [(km(c, xy), n) for n, xy in LOCALITIES.items() if n != name]
    return [n for d, n in sorted(out) if d <= within_km]
