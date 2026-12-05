"""Pull Bengaluru rental listings through Apify, normalise them, and write the snapshot.

    .venv/Scripts/python scripts/fetch_listings.py --housing 1500 --mb99 1000
    .venv/Scripts/python scripts/fetch_listings.py --from-raw   # re-normalise saved raw files only

Needs APIFY_TOKEN in .env. Runs both actors in parallel (each takes ~1-3 minutes),
saves their raw output under data/raw/, then builds data/snapshot.json.
Cost on Apify's free plan ($5/month credit): roughly $1.40 per 1,000 Housing.com
listings and $2.50 per 1,000 MagicBricks/99acres listings (vendor-stated).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from steppy.listings import NORMALISERS, area_medians, dedupe, sanitize_facebook, save_snapshot  # noqa: E402

load_dotenv(ROOT / ".env")
API = "https://api.apify.com/v2"
RAW = ROOT / "data" / "raw"

ACTORS = {
    # key: (actor id, input builder, normaliser key)
    "housing": ("themineworks~housing-com-scraper",
                lambda n: {"city": "Bangalore", "listingType": "rent", "maxResults": n}, "housing"),
    "mb99": ("cliqtomedia~india-property-listings",
             lambda n: {"city": "Bangalore", "listingType": "rent", "site": "both", "maxItems": n}, "cliqtomedia"),
    # Public Facebook groups only (data/facebook_groups.json, found with datahamster/facebook-groups-search).
    # n = posts per group, newest first, last 14 days.
    "facebook": ("apify~facebook-groups-scraper",
                 lambda n: {"startUrls": [{"url": g["url"]} for g in fb_groups()], "resultsLimit": n * len(fb_groups()),
                            "viewOption": "CHRONOLOGICAL", "onlyPostsNewerThan": "14 days"}, "facebook"),
}
FB_GROUPS = 3          # how many of the largest public groups to read
COST_CAP_USD = {"facebook": 0.80}   # hard Apify spend cap per run


def fb_groups() -> list[dict]:
    f = ROOT / "data" / "facebook_groups.json"
    groups = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    return sorted(groups, key=lambda g: -(g.get("members") or 0))[:FB_GROUPS]


def start(client: httpx.Client, actor: str, payload: dict, cap: float | None = None) -> str:
    params = {"timeout": 900}
    if cap:
        params["maxTotalChargeUsd"] = cap
    r = client.post(f"{API}/acts/{actor}/runs", json=payload, params=params)
    r.raise_for_status()
    return r.json()["data"]["id"]


def wait(client: httpx.Client, run_id: str) -> dict:
    while True:
        d = client.get(f"{API}/actor-runs/{run_id}").json()["data"]
        if d["status"] in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
            return d
        time.sleep(8)


def items(client: httpx.Client, dataset_id: str) -> list[dict]:
    out, offset = [], 0
    while True:
        r = client.get(f"{API}/datasets/{dataset_id}/items", params={"offset": offset, "limit": 1000, "clean": 1})
        r.raise_for_status()
        batch = r.json()
        out += batch
        if len(batch) < 1000:
            return out
        offset += 1000


def fetch(counts: dict[str, int]) -> None:
    token = os.getenv("APIFY_TOKEN")
    if not token:
        sys.exit("APIFY_TOKEN is not set. Add it to .env (see .env.example).")
    RAW.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=60) as client:
        runs = {}
        for key, n in counts.items():
            if n <= 0:
                continue
            actor, build, _ = ACTORS[key]
            if key == "facebook" and not fb_groups():
                print("facebook: no public groups in data/facebook_groups.json, skipped")
                continue
            runs[key] = start(client, actor, build(n), COST_CAP_USD.get(key))
            print(f"started {key}: run {runs[key]}")
        for key, run_id in runs.items():
            t0 = time.time()
            d = wait(client, run_id)
            print(f"{key}: {d['status']} in {time.time() - t0:.0f}s")
            if d["status"] != "SUCCEEDED" and not d.get("defaultDatasetId"):
                continue
            rows = items(client, d["defaultDatasetId"])
            if key == "facebook":  # strip people's details in memory, before anything is written
                rows = [s for s in (sanitize_facebook(r) for r in rows) if s]
            (RAW / f"{key}-{stamp}.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            print(f"{key}: saved {len(rows)} raw rows")


def build_snapshot() -> None:
    listings, seen = [], 0
    for f in sorted(RAW.glob("*.json")):
        key = f.name.split("-")[0]
        norm = NORMALISERS[ACTORS[key][2]]
        rows = json.loads(f.read_text(encoding="utf-8"))
        seen += len(rows)
        listings += [l for l in (norm(r) for r in rows if isinstance(r, dict)) if l is not None]
    # newest copy of each listing id wins
    by_id = {}
    for l in listings:
        by_id[l.id] = l
    merged = dedupe(by_id.values())
    meds = area_medians(merged)
    out = ROOT / "data" / "snapshot.json"
    save_snapshot(merged, out, note="Bengaluru rentals via Apify (Housing.com, MagicBricks, 99acres). Facts and links only.")
    print(f"{seen} raw rows -> {len(by_id)} listings -> {len(merged)} after merging duplicates; "
          f"{len(meds)} area/BHK medians. Wrote {out.relative_to(ROOT)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--housing", type=int, default=1500)
    ap.add_argument("--mb99", type=int, default=1000)
    ap.add_argument("--facebook", type=int, default=0, help="posts per public group (0 = skip)")
    ap.add_argument("--from-raw", action="store_true", help="skip fetching; rebuild from data/raw")
    a = ap.parse_args()
    if not a.from_raw:
        fetch({"housing": a.housing, "mb99": a.mb99, "facebook": a.facebook})
    build_snapshot()
