"""What renters report actually paying, from the Bengaluru Rent Index by bengaluru.rent.

The index is published monthly as a CSV under CC BY 4.0 (free to reuse with credit).
We download that one file; we do not crawl the site (its terms forbid scraping the pins).
Asking rents (portals) run above paid rents; the gap is a negotiation hint.
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Optional

from .places import canonical_locality

CREDIT = "Bengaluru Rent Index by bengaluru.rent (CC BY 4.0)"
URL = "https://bengaluru.rent/data/bengaluru-rent-index-{edition}.csv"


def latest_file(data_dir: Path) -> Optional[Path]:
    files = sorted(data_dir.glob("bengaluru-rent-index-*.csv"))
    return files[-1] if files else None


def load(data_dir: Path) -> dict[tuple[str, int], dict]:
    """{(locality, bhk): {"paid_median", "reports", "change_pct", "edition"}} for areas we know."""
    f = latest_file(data_dir)
    if not f:
        return {}
    out = {}
    with f.open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            loc = canonical_locality(row.get("area", ""))
            try:
                bhk, med = int(row["bhk"]), int(float(row["median_rent_inr_90d"]))
            except (KeyError, ValueError):
                continue
            if not loc:
                continue
            out[(loc, bhk)] = {
                "paid_median": med,
                "reports": int(row.get("reports_90d") or 0),
                "change_pct": float(row["change_pct"]) if row.get("change_pct") else None,
                "edition": row.get("edition"),
                "source": CREDIT,
            }
    return out
