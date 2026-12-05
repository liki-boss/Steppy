"""Real commute times from the Google Maps Routes API (computeRouteMatrix), with traffic.

Filtering still uses fast straight-line estimates over every listing; only the homes Steppy
is about to present get real minutes, for a weekday 9:30 IST departure. Results are cached
per (listing, workplace, mode) so a listing is priced once. Without GOOGLE_MAPS_API_KEY
nothing changes: minutes stay labelled as estimates.
"""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

import httpx

URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
IST = timezone(timedelta(hours=5, minutes=30))
MODES = {"bike": "TWO_WHEELER", "car": "DRIVE"}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="routes")
WAIT_S = float(os.getenv("STEPPY_ROUTES_WAIT_S", "1.2"))   # longest a spoken reply waits for Google Maps


def next_peak(now: Optional[datetime] = None) -> str:
    """Next weekday 09:30 IST, as RFC 3339 UTC (Routes needs a future time for traffic)."""
    now = now or datetime.now(IST)
    d = now.astimezone(IST).replace(hour=9, minute=30, second=0, microsecond=0)
    if d <= now:
        d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Commutes:
    def __init__(self, cache_path: Path):
        self.path = cache_path
        self.cache: dict[str, int] = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    @staticmethod
    def enabled() -> bool:
        return bool(os.getenv("GOOGLE_MAPS_API_KEY"))

    def minutes(self, homes: Iterable, anchor, mode: str = "bike", wait: float | None = None) -> dict[str, int]:
        """{listing_id: minutes} for homes with coordinates, from the cache plus one matrix call.

        The call gets `wait` seconds (default WAIT_S). If Google Maps is slower, the reply goes
        ahead with what's cached (the rest stay labelled as estimates) and the call finishes in
        the background, so the next search has them. A voice reply never waits on a slow API.
        """
        homes = [h for h in homes if h.lat is not None]
        todo = [h for h in homes if self._key(h, anchor, mode) not in self.cache]
        if todo and self.enabled():
            fut = _pool.submit(self._fetch, todo, anchor, mode)
            try:
                fut.result(timeout=WAIT_S if wait is None else wait)
            except FutureTimeout:
                pass
        return {h.id: self.cache[self._key(h, anchor, mode)] for h in homes if self._key(h, anchor, mode) in self.cache}

    def prefetch(self, homes: Iterable, anchor, mode: str = "bike") -> None:
        """Price homes likely to be shown next, in the background."""
        todo = [h for h in homes if h.lat is not None and self._key(h, anchor, mode) not in self.cache]
        if todo and self.enabled():
            _pool.submit(self._fetch, todo, anchor, mode)

    @staticmethod
    def _key(h, anchor, mode: str) -> str:
        return f"{h.id}|{anchor.name}|{mode}"

    def _fetch(self, todo: list, anchor, mode: str) -> None:
        body = {
            "origins": [{"waypoint": {"location": {"latLng": {"latitude": h.lat, "longitude": h.lng}}}}
                        for h in todo[:25]],
            "destinations": [{"waypoint": {"location": {"latLng": {"latitude": anchor.lat,
                                                                    "longitude": anchor.lng}}}}],
            "travelMode": MODES[mode],
            "routingPreference": "TRAFFIC_AWARE",
            "departureTime": next_peak(),
        }
        r = httpx.post(URL, json=body, timeout=15, headers={
            "X-Goog-Api-Key": os.environ["GOOGLE_MAPS_API_KEY"],
            "X-Goog-FieldMask": "originIndex,destinationIndex,duration,condition"})
        r.raise_for_status()
        with _lock:
            for el in r.json():
                if el.get("condition") == "ROUTE_EXISTS" and "duration" in el:
                    h = todo[el["originIndex"]]
                    self.cache[self._key(h, anchor, mode)] = max(1, round(int(el["duration"].rstrip("s")) / 60))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.cache))
