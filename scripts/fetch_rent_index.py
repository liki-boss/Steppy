"""Download the latest monthly Bengaluru Rent Index CSV from bengaluru.rent (CC BY 4.0).

    .venv/Scripts/python scripts/fetch_rent_index.py

One small file a month, published for reuse. We do not crawl the site: its terms forbid
scraping the individual pins. Credit: "Bengaluru Rent Index by bengaluru.rent (CC BY 4.0)".
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
URL = "https://bengaluru.rent/data/bengaluru-rent-index-{}.csv"


def editions(today: date, back: int = 3):
    y, m = today.year, today.month
    for _ in range(back):
        yield f"{y:04d}-{m:02d}"
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)


def main() -> None:
    out_dir = ROOT / "data"
    out_dir.mkdir(exist_ok=True)
    for ed in editions(date.today()):
        dest = out_dir / f"bengaluru-rent-index-{ed}.csv"
        if dest.exists():
            print(f"already have {dest.name}")
            return
        r = httpx.get(URL.format(ed), timeout=30, headers={"User-Agent": "Steppy/0.1 (hackathon prototype)"})
        if r.status_code == 200 and r.text.startswith("edition,"):
            dest.write_text(r.text, encoding="utf-8")
            print(f"saved {dest.name} ({r.text.count(chr(10))} rows)")
            return
    sys.exit("no recent edition found")


if __name__ == "__main__":
    main()
