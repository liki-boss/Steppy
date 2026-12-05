"""A synthetic Bengaluru snapshot for development and tests.

Clearly labelled sample data: source "sample", no URLs. Rents are generated around
made-up per-area levels so the agent has something realistic-shaped to work on
before the first Apify scrape. Do not present these as real listings.
"""
from __future__ import annotations

import random
from datetime import date, timedelta

from .model import Listing
from .places import LOCALITIES

# Made-up 1BHK rent levels per area (INR / month). Other BHKs scale from these.
LEVEL_1BHK = {
    "Koramangala": 28000, "Indiranagar": 30000, "HSR Layout": 26000, "Domlur": 26000,
    "Bellandur": 25000, "Kadubeesanahalli": 24000, "Sarjapur Road": 22000, "Agara": 21000,
    "Marathahalli": 20000, "Whitefield": 20000, "Brookefield": 21000, "Kundalahalli": 20000,
    "Panathur": 19000, "Mahadevapura": 19000, "Hoodi": 18000, "Varthur": 17000, "KR Puram": 15000,
    "BTM Layout": 18000, "Bommanahalli": 15000, "Begur": 14000, "Hulimavu": 15000,
    "Electronic City": 14000, "Bannerghatta Road": 17000, "Jayanagar": 20000, "JP Nagar": 18000,
    "Banashankari": 15000, "Basavanagudi": 19000, "Malleshwaram": 22000, "Rajajinagar": 18000,
    "Hebbal": 22000, "Yelahanka": 14000, "RT Nagar": 17000, "HBR Layout": 17000,
    "Kalyan Nagar": 20000, "Hennur": 18000, "Thanisandra": 17000, "Frazer Town": 21000, "Ulsoor": 25000,
}
BHK_SCALE = {0: 0.6, 1: 1.0, 2: 1.6, 3: 2.3}
BHK_WEIGHTS = [(0, 0.08), (1, 0.32), (2, 0.42), (3, 0.18)]
SQFT = {0: 350, 1: 600, 2: 1050, 3: 1500}
AMENITIES = ["Lift", "Power backup", "Covered parking", "Gym", "Swimming pool", "Security",
             "Gated community", "Balcony", "Water supply 24x7", "Clubhouse"]


def _pick(rng: random.Random, weighted):
    r, acc = rng.random(), 0.0
    for v, w in weighted:
        acc += w
        if r <= acc:
            return v
    return weighted[-1][0]


def generate(n_per_area: tuple[int, int] = (14, 30), seed: int = 7, today: date | None = None) -> list[Listing]:
    rng = random.Random(seed)
    today = today or date(2026, 12, 1)
    out: list[Listing] = []
    for area, level in LEVEL_1BHK.items():
        lat0, lng0 = LOCALITIES[area]
        for i in range(rng.randint(*n_per_area)):
            bhk = _pick(rng, BHK_WEIGHTS)
            rent = level * BHK_SCALE[bhk] * rng.lognormvariate(0, 0.16)
            rent = int(round(rent / 500.0) * 500)
            furnishing = _pick(rng, [("furnished", 0.25), ("semi", 0.45), ("unfurnished", 0.22), (None, 0.08)])
            if furnishing == "furnished":
                rent = int(round(rent * 1.08 / 500.0) * 500)
            out.append(Listing(
                id=f"sample:{area[:4].lower().replace(' ', '')}{i:02d}",
                source="sample",
                source_url=None,
                rent=rent,
                bhk=bhk,
                locality=area,
                deposit=rent * rng.choice([2, 3, 5, 6]),
                sqft=int(SQFT[bhk] * rng.uniform(0.85, 1.2)),
                furnishing=furnishing,
                pets=_pick(rng, [(True, 0.18), (False, 0.12), (None, 0.70)]),
                tenant_pref=_pick(rng, [("family", 0.25), ("bachelor", 0.10), (None, 0.65)]),
                listed_by=_pick(rng, [("owner", 0.45), ("agent", 0.50), ("builder", 0.05)]),
                lat=round(lat0 + rng.uniform(-0.009, 0.009), 5),
                lng=round(lng0 + rng.uniform(-0.009, 0.009), 5),
                posted_at=(today - timedelta(days=rng.randint(0, 60))).isoformat(),
                amenities=rng.sample(AMENITIES, rng.randint(1, 5)),
                title=f"{'1RK' if bhk == 0 else f'{bhk}BHK'} in {area} (sample)",
            ))
    return out
