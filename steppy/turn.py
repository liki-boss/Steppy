"""One conversation turn through the real voice bridge, for apps that work turn by turn (Streamlit).

The web page keeps one socket open for the whole call. A Streamlit app reruns its script on every
click, so it plays one turn at a time instead: open the bridge with the tab's session id, send what
the person typed, said or tapped, collect everything Steppy sends back (speech, transcript, homes,
panels) until the turn is done, then hang up. The session (brief, homes, owner questions) stays in
the SessionStore, and Gemini's session-resumption handle carries the conversation's memory into the
next turn. Guardrails, tools and grounding are exactly the ones the web page uses.
"""
from __future__ import annotations

import asyncio
import io
import json
import time
import wave
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import WebSocketDisconnect

from .live import Bridge, SessionStore

MIC_RATE = 16000          # what Gemini Live expects from the microphone
SPEECH_RATE = 24000       # what it speaks back
FRAME = MIC_RATE // 10 * 2  # 100 ms of 16-bit mono


class TurnSocket:
    """Just enough of Starlette's WebSocket for the bridge, collecting what it sends."""

    def __init__(self, sid: str, role: str = "tenant"):
        self.query_params = {"sid": sid, "role": role}
        self.headers: dict = {}
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.events: asyncio.Queue = asyncio.Queue()
        self.audio = bytearray()
        self.closed = False

    async def accept(self):
        pass

    async def receive(self):
        msg = await self.inbox.get()
        return {"type": "websocket.disconnect"} if msg is None else msg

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
        self.audio += b
        await self.events.put({"type": "audio", "n": len(b)})

    async def close(self, code: int = 1000):
        self.closed = True

    def send(self, msg: dict) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(msg)})

    def send_audio(self, pcm16k: bytes) -> None:
        for i in range(0, len(pcm16k), FRAME):
            self.inbox.put_nowait({"type": "websocket.receive", "bytes": pcm16k[i:i + FRAME]})

    def hang_up(self):
        self.closed = True
        self.inbox.put_nowait(None)


@dataclass
class Turn:
    mode: str = ""                       # "live" (Gemini) or "offline" (typed replies from the tools)
    heard: str = ""                      # what Gemini heard the person say (voice turns), personal data removed
    said: str = ""                       # what Steppy said
    audio: bytes = b""                   # Steppy's speech, 24 kHz mono PCM16
    events: list[dict] = field(default_factory=list)
    seconds: float = 0.0

    def last(self, kind: str) -> Optional[dict]:
        return next((e for e in reversed(self.events) if e.get("type") == kind), None)

    def wav(self) -> bytes:
        return pcm_to_wav(self.audio, SPEECH_RATE)


async def play_turn(get_market, store: SessionStore, sid: str, sends: list[Any], role: str = "tenant",
                    commutes=None, timeout: float = 60.0, on_event=None) -> Turn:
    """Run one turn. sends: dicts (typed text, taps) or bytes (16 kHz PCM16 speech).
    on_event(turn, event) is called as each event arrives, so a page can show the reply as it's spoken."""
    ws = TurnSocket(sid, role)
    bridge = Bridge(get_market, commutes=commutes, sessions=store)
    task = asyncio.create_task(bridge.run(ws))
    turn, t0 = Turn(), time.perf_counter()
    deadline = time.time() + timeout

    async def next_event(wait: float) -> Optional[dict]:
        try:
            return await asyncio.wait_for(ws.events.get(), timeout=max(0.05, min(wait, deadline - time.time())))
        except asyncio.TimeoutError:
            return None

    # wait for the bridge to say which mode it's in, keeping the screen state it sends first
    while time.time() < deadline and not turn.mode:
        ev = await next_event(20)
        if ev is None:
            break
        turn.events.append(ev)
        if ev.get("type") == "mode":
            turn.mode = ev["mode"]
    for s in sends:
        ws.send_audio(s) if isinstance(s, (bytes, bytearray)) else ws.send(s)
    if any(isinstance(s, (bytes, bytearray)) for s in sends):
        ws.send_audio(bytes(FRAME * 12))      # 1.2 s of silence: the end of the person's turn
        ws.send({"type": "mic_off"})

    spoke = False
    while time.time() < deadline:
        ev = await next_event(15 if not spoke else 8)
        if ev is None:
            break                              # nothing more is coming (a tap with no spoken reply)
        if ev.get("type") != "audio":
            turn.events.append(ev)
        k = ev.get("type")
        if on_event is not None and k != "audio":
            try:
                on_event(turn, ev)
            except Exception:
                pass                           # a display problem must never break the conversation
        if k == "heard":
            turn.heard = ev.get("full") or (turn.heard + " " + ev.get("text", "")).strip()
        elif k == "steppy":
            turn.said = ev["text"] if ev.get("final") else turn.said + ev.get("text", "")
            spoke = True
        elif k == "turn_done" and (spoke or turn.mode == "offline"):
            # the output guard reports just after turn_done; if it asked for a correction, keep listening
            ev2 = await next_event(1.5)
            if ev2 and ev2.get("type") == "guard" and ev2.get("corrected"):
                turn.events.append(ev2)
                spoke, turn.said = False, turn.said + " "
                continue
            if ev2:
                turn.events.append(ev2)
            break
        elif k in ("error",) or (k == "mode" and ev.get("mode") == "offline" and turn.mode == "live"):
            turn.mode = ev.get("mode", turn.mode)
    ws.hang_up()
    try:
        await asyncio.wait_for(task, 10)
    except Exception:
        task.cancel()
    while not ws.events.empty():               # anything sent while hanging up (final picks, state)
        ev = ws.events.get_nowait()
        if ev.get("type") != "audio":
            turn.events.append(ev)
    turn.said = " ".join(turn.said.split())
    turn.audio = bytes(ws.audio)
    turn.seconds = round(time.perf_counter() - t0, 2)
    return turn


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def wav_to_pcm16k(data: bytes) -> bytes:
    """Any PCM WAV (the browser recorder's) -> 16 kHz mono PCM16 for Gemini."""
    import numpy as np
    with wave.open(io.BytesIO(data), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}[width]
    x = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    if width == 1:
        x = (x - 128) * 256
    elif width == 4:
        x = x / 65536
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if rate != MIC_RATE and len(x):
        n = int(len(x) * MIC_RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()
