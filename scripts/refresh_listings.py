"""Daily refresh: pull only NEW listings, rebuild the snapshot, and queue saved-search alerts.

    .venv/Scripts/python scripts/refresh_listings.py            # ~$0.10-0.30 a day on Apify
    .venv/Scripts/python scripts/refresh_listings.py --no-fetch # just re-run alerts

Housing.com runs in monitorMode (only listings new since its last run). MagicBricks/99acres has
no such mode, so it fetches a small newest-first batch; duplicates are merged by listing id.
The running server picks up the new snapshot on the next conversation (no restart needed).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_listings  # noqa: E402

from steppy import rent_index  # noqa: E402
from steppy.alerts import Alerts  # noqa: E402
from steppy.listings import load_snapshot  # noqa: E402
from steppy.owners import OwnerListings  # noqa: E402
from steppy.search import Market  # noqa: E402

fetch_listings.ACTORS["housing"] = (
    "themineworks~housing-com-scraper",
    lambda n: {"city": "Bangalore", "listingType": "rent", "maxResults": n, "monitorMode": True},
    "housing",
)


def main(housing: int, mb99: int, fetch: bool, facebook: int = 0) -> None:
    if fetch:
        fetch_listings.fetch({"housing": housing, "mb99": mb99, "facebook": facebook})
        fetch_listings.build_snapshot()
    data = ROOT / "data"
    listings, _ = load_snapshot(data / "snapshot.json")
    owners = OwnerListings(data / "owner_listings.json").listings()
    market = Market(owners + listings, paid_index=rent_index.load(data))
    counts = Alerts(data / "alerts.json").refresh(market)
    waiting = {k: v for k, v in counts.items() if v}
    print(f"alerts: {len(counts)} saved searches, {len(waiting)} with new homes waiting {waiting or ''}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--housing", type=int, default=150)
    ap.add_argument("--mb99", type=int, default=60)
    ap.add_argument("--facebook", type=int, default=0, help="posts per public group (about $0.005 each)")
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args()
    main(a.housing, a.mb99, not a.no_fetch, a.facebook)
