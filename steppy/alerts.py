"""Saved searches: Steppy remembers a tenant's brief and tells them when new homes fit.

A saved brief records the homes that matched when it was saved. After each listings refresh
(scripts/refresh_listings.py), any newly matching home is queued for that tenant. The page
shows them on the next visit, and Steppy mentions them.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .model import Brief
from .search import Market


class Alerts:
    def __init__(self, path: Path):
        self.path = path

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def save(self, brief: Brief, market: Market, alert_id: Optional[str] = None) -> str:
        data = self._load()
        aid = alert_id if alert_id in data else secrets.token_urlsafe(9)
        data[aid] = {
            "brief": brief.to_dict(),
            "seen": sorted(l.id for l in market.matching(brief)),
            "new": [],
            "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self._save(data)
        return aid

    def refresh(self, market: Market) -> dict[str, int]:
        """Queue homes that now match and weren't there before. Returns new counts per alert."""
        data, counts = self._load(), {}
        for aid, a in data.items():
            brief = Brief.from_dict(a["brief"])
            seen = set(a["seen"]) | set(a["new"])
            fresh = [l.id for l in market.matching(brief) if l.id not in seen]
            a["new"] = a["new"] + fresh
            counts[aid] = len(a["new"])
        self._save(data)
        return counts

    def get(self, aid: str, market: Market) -> Optional[dict]:
        a = self._load().get(aid)
        if not a:
            return None
        brief = Brief.from_dict(a["brief"])
        picks = [market._score(market.by_id[i], brief) for i in a["new"] if i in market.by_id]
        picks.sort(key=lambda p: -p.score)
        return {"id": aid, "brief": a["brief"], "new_count": len(picks),
                "homes": [p.to_dict() for p in picks[:5]], "saved_at": a["saved_at"]}

    def mark_seen(self, aid: str) -> None:
        data = self._load()
        if aid in data:
            data[aid]["seen"] = sorted(set(data[aid]["seen"]) | set(data[aid]["new"]))
            data[aid]["new"] = []
            self._save(data)
