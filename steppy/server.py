"""Steppy web server: the page, one WebSocket per conversation, and a few small APIs.

Run:  .venv/Scripts/python -m uvicorn steppy.server:app --port 8080
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import guard, rent_index
from .alerts import Alerts
from .commute import Commutes
from .listings import load_snapshot, save_snapshot
from .live import Bridge
from .model import Brief
from .owners import OwnerListings
from .sample_data import generate
from .search import Market

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("steppy")

owners = OwnerListings(DATA / "owner_listings.json")
alerts = Alerts(DATA / "alerts.json")
commutes = Commutes(DATA / "commute_cache.json")


def snapshot_path() -> Path:
    path = Path(os.getenv("STEPPY_SNAPSHOT", DATA / "snapshot.json"))
    path = path if path.is_absolute() else ROOT / path
    if path.exists():
        return path
    sample = DATA / "sample_snapshot.json"
    if not sample.exists():
        save_snapshot(generate(), sample, note="SYNTHETIC sample data for development. Not real listings.")
    return sample


class MarketHolder:
    """The current market, rebuilt when the snapshot, owner listings or rent index change on disk."""

    def __init__(self):
        self._lock = threading.Lock()
        self._key = None
        self.market: Market | None = None
        self.meta: dict = {}

    def _files(self):
        paths = [snapshot_path(), owners.path, rent_index.latest_file(DATA) or DATA / "none"]
        return tuple((str(p), p.stat().st_mtime if p.exists() else 0) for p in paths)

    def get(self) -> Market:
        with self._lock:
            key = self._files()
            if key != self._key:
                path = snapshot_path()
                listings, meta = load_snapshot(path)
                mine = owners.listings()
                self.market = Market(mine + listings, paid_index=rent_index.load(DATA))
                self.meta = {"file": path.name, **meta, "owner_listings": len(mine),
                             "rent_index": (rent_index.latest_file(DATA) or Path("")).name}
                self._key = key
                log.info("market: %d listings (%d from owners) from %s; %d paid-rent rows",
                         len(self.market.listings), len(mine), path.name, len(self.market.paid_index))
            return self.market


holder = MarketHolder()
holder.get()
ALLOWED_ORIGINS = {o.strip() for o in os.getenv("STEPPY_ALLOWED_ORIGINS", "").split(",") if o.strip()}
bridge = Bridge(holder.get, alerts=alerts, owners=owners, commutes=commutes,
                guard_log=DATA / "guard_log.jsonl", allowed_origins=ALLOWED_ORIGINS)
app = FastAPI(title="Steppy", docs_url=None, redoc_url=None, openapi_url=None)   # no public API explorer
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self' ws: wss:; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Browser-side protections for every response, and a size cap on request bodies."""
    if int(request.headers.get("content-length") or 0) > 64_000:
        return JSONResponse({"detail": "request too large"}, status_code=413)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
    resp.headers["Cache-Control"] = resp.headers.get("Cache-Control", "no-store")
    return resp


def _client(request: Request) -> str:
    return request.client.host if request.client else "local"


def _limit(request: Request, bucket: str, n: int, per_s: int) -> None:
    if not guard.LIMITER.allow(f"{bucket}:{_client(request)}", n, per_s):
        raise HTTPException(429, "too many requests, please wait a little")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html")


@app.get("/api/meta")
def api_meta():
    m = holder.get()
    return JSONResponse({"listings": len(m.listings), "snapshot": holder.meta.get("file"),
                         "built_at": holder.meta.get("built_at"), "note": holder.meta.get("note", ""),
                         "owner_listings": holder.meta.get("owner_listings", 0),
                         "rent_index": holder.meta.get("rent_index"),
                         "real_commutes": Commutes.enabled(),
                         "voice": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
                                       or os.getenv("GOOGLE_GENAI_USE_VERTEXAI"))})


class CheckIn(BaseModel):
    text: str
    brief: dict | None = None


@app.post("/api/check")
def api_check(body: CheckIn, request: Request):
    from .checker import check
    _limit(request, "check", 10, 300)
    try:
        brief = Brief.from_dict(body.brief) if body.brief else Brief()
    except Exception:
        raise HTTPException(400, "bad brief")
    return check(body.text[:guard.MAX_PASTE], holder.get(), brief)


@app.get("/api/alerts/{aid}")
def api_alert(aid: str, request: Request):
    _limit(request, "alerts", 30, 60)
    if not guard.ALERT_ID.match(aid):
        raise HTTPException(404, "no such saved search")
    a = alerts.get(aid, holder.get())
    if not a:
        raise HTTPException(404, "no such saved search")
    return a


@app.post("/api/alerts/{aid}/seen")
def api_alert_seen(aid: str, request: Request):
    _limit(request, "alerts", 30, 60)
    if not guard.ALERT_ID.match(aid):
        raise HTTPException(404, "no such saved search")
    alerts.mark_seen(aid)
    return {"ok": True}


@app.get("/api/contact/{listing_id}")
def api_contact(listing_id: str, request: Request):
    """The contact an owner chose to share, for a listing posted on Steppy. Never for scraped ones.
    Rate-limited, so owners' contacts can't be harvested in bulk."""
    _limit(request, "contact", 10, 3600)
    if not listing_id.startswith("steppy:"):
        raise HTTPException(404, "contact the owner on the original portal")
    c = owners.contact(listing_id)
    if not c:
        raise HTTPException(404, "no contact")
    return {"contact": c}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await bridge.run(websocket)
