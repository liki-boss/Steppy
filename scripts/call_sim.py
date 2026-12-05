"""Drive the real voice bridge (steppy.live.Bridge) without a browser, and time every turn.

    .venv/Scripts/python scripts/call_sim.py            # the broker demo call below
    .venv/Scripts/python scripts/call_sim.py --drop 3   # drop the connection after turn 3, then carry on

Each line is sent the way the page sends typed text. Steppy answers through Gemini Live (audio plus
transcript). For each turn this prints the tools called, what Steppy said, and how long until its
voice started ("first audio"), which is what the tenant feels as latency. --drop N closes the
browser socket after turn N and reconnects with the same session id, the way the page does after a
network blip, to check the conversation carries on.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from fastapi import WebSocketDisconnect  # noqa: E402

from steppy import rent_index  # noqa: E402
from steppy.commute import Commutes  # noqa: E402
from steppy.grounding import audit, results_of  # noqa: E402
from steppy.listings import load_snapshot  # noqa: E402
from steppy.live import Bridge, SessionStore  # noqa: E402
from steppy.search import Market  # noqa: E402

CALL = [
    "Hi! I'm moving to Bengaluru for a job at Embassy Tech Village. I need a 2BHK, budget up to 40k.",
    "Within 30 minutes of the office please. And I have a dog.",
    "Tell me about the first one. Is there power backup and 24 hour water?",
    "Can I cook non-veg there? And what about parking for my car?",
    "Is 40 thousand fair for it? Can I bargain?",
    "The owner said 40 is final. What should I do?",
    "Okay. What should I ask the owner before I visit, and how do I reach them?",
]


class FakeWS:
    """Just enough of Starlette's WebSocket for the bridge."""

    def __init__(self, sid: str):
        self.query_params = {"sid": sid}
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.events: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def accept(self):
        pass

    async def receive(self):
        msg = await self.inbox.get()
        if msg is None:
            return {"type": "websocket.disconnect"}
        return msg

    async def receive_text(self):
        m = await self.receive()
        if m["type"] == "websocket.disconnect":
            raise WebSocketDisconnect()
        return m["text"]

    async def send_text(self, t: str):
        if self.closed:
            raise WebSocketDisconnect()
        await self.events.put(json.loads(t))

    async def send_bytes(self, b: bytes):
        if self.closed:
            raise WebSocketDisconnect()
        await self.events.put({"type": "audio", "n": len(b)})

    def say(self, text: str):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"type": "text", "text": text})})

    def hang_up(self):
        self.closed = True
        self.inbox.put_nowait(None)


async def wait_for(ws: FakeWS, kind: str, timeout: float = 20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            ev = await asyncio.wait_for(ws.events.get(), timeout=end - time.time())
        except asyncio.TimeoutError:
            break
        if ev.get("type") == kind:
            return ev
    return None


async def turn(ws: FakeWS, line: str, session_of=None, heard: list | None = None) -> dict:
    print(f"\nTENANT: {line}")
    t0 = time.perf_counter()
    ws.say(line)
    said, tools, first, audio, panels, lat = [], [], None, 0, [], None
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            ev = await asyncio.wait_for(ws.events.get(), timeout=deadline - time.time())
        except asyncio.TimeoutError:
            break
        k = ev.get("type")
        if k == "audio":
            first = first or (time.perf_counter() - t0)
            audio += ev["n"]
        elif k == "steppy":
            said.append(ev["text"])
        elif k == "tool":
            tools.append(ev["name"])
        elif k in ("questions", "negotiation") and not ev.get("quiet"):
            panels.append(k)
        elif k == "latency":
            lat = ev
        elif k == "turn_done" and (said or audio):
            break
        elif k == "mode" and ev.get("mode") == "offline":
            print("  (fell back to offline:", ev.get("note"), ")")
            break
    text = " ".join("".join(said).split())
    print(f"  tools: {', '.join(tools) or 'none'}" + (f"   panels: {', '.join(panels)}" if panels else ""))
    print(f"  first audio {first or 0:.2f}s" + (f" (tools took {lat['tool_ms']} ms)" if lat and lat.get("tools") else "")
          + f", {audio / 48000:.1f}s of speech")
    print(f"STEPPY: {text}")
    bad = []
    if session_of is not None:
        heard = (heard if heard is not None else []) + [line]
        bad = audit(text, results_of(session_of().tool_log), heard)
        print("  grounding: " + ("every number came from a tool or the tenant" if not bad else f"NOT FROM A TOOL: {bad}"))
    return {"first": first, "tools": tools, "tool_ms": (lat or {}).get("tool_ms", 0), "ungrounded": bad}


async def main(lines: list[str], drop: int | None) -> None:
    snap = ROOT / "data" / "snapshot.json"
    market = Market(load_snapshot(snap)[0], paid_index=rent_index.load(ROOT / "data"))
    bridge = Bridge(lambda: market, commutes=Commutes(ROOT / "data" / "commute_cache.json"), sessions=SessionStore())
    sid = f"sim-{int(time.time())}"
    ws = FakeWS(sid)
    task = asyncio.create_task(bridge.run(ws))
    mode = await wait_for(ws, "mode")
    print(f"connected: {mode}")
    stats, heard = [], []
    session_of = lambda: bridge.sessions.get(sid, "tenant")  # noqa: E731
    for i, line in enumerate(lines, 1):
        stats.append(await turn(ws, line, session_of, heard))
        heard.append(line)
        if drop and i == drop:
            print("\n-- network drop: the page reconnects with the same session id --")
            ws.hang_up()
            await asyncio.wait_for(task, 10)
            ws = FakeWS(sid)
            t0 = time.perf_counter()
            task = asyncio.create_task(bridge.run(ws))
            mode = await wait_for(ws, "mode")
            print(f"reconnected in {time.perf_counter() - t0:.2f}s: resumed={mode and mode.get('resumed')}")
    ws.hang_up()
    try:
        await asyncio.wait_for(task, 10)
    except Exception:
        pass
    flagged = [p for s in stats for p in s["ungrounded"]]
    print(f"\ngrounding: {sum(1 for s in stats if not s['ungrounded'])}/{len(stats)} turns clean"
          + (f"; flagged: {flagged}" if flagged else ""))
    firsts = [s["first"] for s in stats if s["first"]]
    plain = [s["first"] for s in stats if s["first"] and not s["tools"]]
    tooly = [s["first"] for s in stats if s["first"] and s["tools"]]
    print("\nfirst audio, all turns: median %.2fs, worst %.2fs" % (statistics.median(firsts), max(firsts)))
    if plain:
        print("  turns without tools: median %.2fs" % statistics.median(plain))
    if tooly:
        print("  turns with tools:    median %.2fs (our tools: median %d ms)"
              % (statistics.median(tooly), statistics.median(s["tool_ms"] for s in stats if s["tools"])))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("lines", nargs="*")
    ap.add_argument("--drop", type=int, help="drop and reconnect after this turn")
    a = ap.parse_args()
    asyncio.run(main(a.lines or CALL, a.drop))
