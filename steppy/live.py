"""Bridge one browser tab to the Gemini Live API.

Browser -> server: binary frames = 16 kHz mono PCM16 mic audio; text frames = JSON
  {"type": "text", "text": ...}   typed message (also works without a mic)
  {"type": "remove", "field": ...} the tenant tapped a chip away
Server -> browser: binary frames = 24 kHz mono PCM16 speech; text frames = JSON
  state / picks / heard / steppy / interrupted / turn_done / error / mode

Without GEMINI_API_KEY the bridge runs "offline": typed text only, replies built from
the same tools, so the page and the search can be developed with no key.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Optional

from fastapi import WebSocket, WebSocketDisconnect

from . import guard
from .guard import SCOPE, TONE
from .places import LOCALITIES, WORKPLACES
from .search import Market
from .session import Session

log = logging.getLogger("steppy.live")

MODEL = os.getenv("STEPPY_LIVE_MODEL", "gemini-3.8-live")
VOICE = os.getenv("STEPPY_VOICE", "Kore")

SYSTEM = """You are Steppy, a rental broker in Bengaluru who works only for the tenant. You talk the way a
good local broker does on a call: warm, quick, practical and honest. You are an AI and never pretend
to be a person.

The conversation
- Learn what matters the way a broker does, over the conversation, not like a form: where they work,
  rough rent, bedrooms, who's moving in, pets, furnishing, what's a must and what's a nice-to-have.
  Ask only what changes the search; at most two questions before the first search.
- Talk about homes like a broker, not like a listing: lead with the one that fits best and say why in
  plain words; mention there are more on screen rather than going through them all. Never read out
  lists, links or IDs. Don't call homes "great options" or "perfect"; say what's good about this one.
- Asked which home you'd pick, recommend from their needs and the homes' facts ("For you and your sister,
  the Yelahanka one fits best: it's furnished and twenty minutes from work"), not as a
  personal taste ("I'd go with…").
- Never repeat a sentence you've already said. If they ask about something you already covered, confirm
  it in a few words and add something new.
- After showing homes, offer one useful next step: the commute, what to ask the owner, or whether
  there's room on the rent.
- If they interrupt, stop and answer what they just said; don't restart what you were saying. If they
  hesitate, offer a simple choice.
- Match their language mix (English, Hindi, Hinglish, Kannada), and switch when they do.

Facts: the tools decide what is true
- Call update_brief whenever they state, change or drop a preference, before you reply. Pass only
  what they just said. It returns the count, the best three homes with reasons, and ways_out.
- Never state a rent, count, commute, amenity, deposit or any fact about a home or an area unless a
  tool returned it in this conversation. Commute minutes marked Google Maps are morning-traffic
  times; others are estimates, so say "about".
- Don't do arithmetic on the numbers yourself (savings, differences, totals, per-day): say the numbers
  the tools gave, as they gave them.
- Any question about a specific home (water, parking, floor, food rules, lock-in, anything): call
  ask_about_home with their question. Say what the listing says as the listing's claim ("the listing
  says there's power backup"). If it isn't on the listing, say so plainly and that you've added it to
  their questions for the owner. Never guess and never fill a gap with what's "usual".
- When they're ready to contact an owner, or ask what they should ask: call owner_questions and tell
  them how to reach the owner. You never call, message or visit owners yourself, can't book visits,
  and never collect or share phone numbers. Only offer what your tools can do.
- Never say "no results". When few or none fit, offer the top one or two ways_out.
- When their budget is below the area's usual rent (usual_rent), say so with the number, and name a
  cheaper area nearby if a tool gave you one.
- Must-haves are filters; things they'd merely like are nice-to-haves (furnishing_must false).

Negotiating
- When they ask about the price, bargaining, or whether a rent is fair: call negotiate for that home.
- Coach them using only its numbers: what similar homes ask, what renters report paying (credit the
  Bengaluru Rent Index by bengaluru.rent), how long it's been listed, the suggested opening offer and
  what to settle near, and the other levers (deposit, maintenance, a longer stay).
- Be honest about the room: if it says little, say the rent looks fair and suggest the levers instead.
- You never know the owner's bottom line and never claim to. Never promise a discount. Remind them
  not to pay any token or advance before seeing the home and the agreement.
- If they tell you what the owner said, coach the next move from the same numbers; invent none. If the
  owner says the rent is final, respect it: move to the levers (deposit, maintenance, move-in date, a
  longer stay) or offer similar homes; don't push the same rent offer again.

When they pick a home, call open_listing.

""" + TONE + chr(10) + SCOPE


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, **({"required": required} if required else {})}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "update_brief",
        "description": "Record what the tenant just said they want (only the fields they mentioned), "
                       "then search. Returns count, total, top three homes with reasons, ways_out when "
                       "few fit, and usual_rent for the area.",
        "parameters_json_schema": _schema({
            "bhk": {"type": "array", "items": {"type": "integer"}, "description": "Bedrooms; 0 means 1RK/studio."},
            "budget": {"type": "integer", "description": "Monthly rent in rupees, e.g. 25000."},
            "budget_flexible": {"type": "boolean", "description": "True when they said around/about."},
            "localities": {"type": "array", "items": {"type": "string"}, "description": "Areas they want."},
            "exclude_localities": {"type": "array", "items": {"type": "string"}, "description": "Areas they don't want."},
            "workplace": {"type": "string", "description": "Office, tech park or landmark they commute to."},
            "max_commute_min": {"type": "integer", "description": "Longest commute they accept, in minutes."},
            "pets": {"type": "boolean", "description": "They have a pet, so pets must be allowed."},
            "furnishing": {"type": "string", "enum": ["furnished", "semi", "unfurnished"]},
            "furnishing_must": {"type": "boolean", "description": "False if furnishing is only a nice-to-have."},
            "tenant": {"type": "string", "enum": ["family", "bachelor"]},
            "owner_only": {"type": "boolean", "description": "Only homes listed by owners (no brokerage)."},
            "nice_to_have": {"type": "array", "items": {"type": "string"},
                             "description": "Extras that only affect ranking: parking, gym, balcony, quiet…"},
            "remove": {"type": "array", "items": {"type": "string", "enum": [
                "bhk", "budget", "localities", "exclude_localities", "workplace", "max_commute_min", "pets",
                "furnishing", "tenant", "owner_only", "nice_to_have"]},
                "description": "Preferences the tenant dropped."},
        }),
    },
    {"name": "search_homes", "description": "Search again with the current brief.",
     "parameters_json_schema": _schema({})},
    {"name": "relax_brief", "description": "Single changes to the brief that bring homes back, with counts.",
     "parameters_json_schema": _schema({})},
    {"name": "listing_fact",
     "description": "One field of a home on screen (rank 1-3): rent, deposit, furnishing, pets, sqft, listed_by, "
                    "posted_at, commute. For any other question about a home, use ask_about_home.",
     "parameters_json_schema": _schema({"rank": {"type": "integer"}, "field": {"type": "string"}}, ["rank", "field"])},
    {"name": "ask_about_home",
     "description": "Answer the tenant's question about a home on screen from the listing's own facts (water, power, "
                    "parking, floor, lift, maintenance, move-in date, food rules, lock-in, anything). Whatever the "
                    "listing doesn't say is added to the tenant's questions for the owner.",
     "parameters_json_schema": _schema({"rank": {"type": "integer", "description": "1-3, the home on screen"},
                                        "question": {"type": "string", "description": "The tenant's question, in their words"}},
                                       ["rank", "question"])},
    {"name": "owner_questions",
     "description": "The questions to ask a home's owner before visiting (the tenant's unanswered ones plus the usual "
                    "checks the listing leaves open), how to reach the owner, and a message they can send. Shown on screen.",
     "parameters_json_schema": _schema({"rank": {"type": "integer"}}, ["rank"])},
    {"name": "negotiate",
     "description": "How much room there is on a home's rent, from market numbers: what similar homes ask, what "
                    "renters report paying, days listed, cheaper comparables; a suggested opening offer, what to "
                    "settle near, other levers and a line to say to the owner.",
     "parameters_json_schema": _schema({"rank": {"type": "integer"}}, ["rank"])},
    {"name": "compare_homes", "description": "Side-by-side facts for homes on screen, by rank.",
     "parameters_json_schema": _schema({"ranks": {"type": "array", "items": {"type": "integer"}}}, ["ranks"])},
    {"name": "area_market", "description": "Usual rent in an area by BHK, and cheaper areas nearby.",
     "parameters_json_schema": _schema({"locality": {"type": "string"}, "bhk": {"type": "integer"}}, ["locality"])},
    {"name": "open_listing", "description": "Open the original listing for a home on screen (rank 1-3).",
     "parameters_json_schema": _schema({"rank": {"type": "integer"}}, ["rank"])},
]

# Area and workplace names help the speech recogniser hear Bengaluru place names right.
VOCAB = sorted(set(LOCALITIES) | set(WORKPLACES) | {"BHK", "1RK", "semi-furnished", "brokerage"})

OWNER_SYSTEM = """You are Steppy, helping a Bengaluru home owner list their home for rent by talking.
- Ask for what's missing, one short question at a time: area, BHK, monthly rent, deposit,
  furnishing, whether pets are fine, who they prefer (family/bachelors). Don't ask for more than that.
- Call draft_listing every time they tell you something about the home. It returns the draft, what's
  still missing, and how their rent compares with similar listings (advice). Use only those numbers.
- If their rent is well above similar homes, say so plainly with the number, and let them decide.
- When nothing is missing, read the listing back in one or two sentences and ask how tenants should
  reach them (a phone number or email they choose to share). Then call publish_listing with it.
- Never invent market numbers. Speak briefly, match their language mix.
- A listing can't exclude tenants by religion, caste, community or origin; if asked, say kindly that Steppy
  can't include that, and offer family/bachelor preference instead.

""" + TONE + chr(10) + SCOPE

OWNER_TOOLS: list[dict[str, Any]] = [
    {"name": "draft_listing",
     "description": "Record facts the owner just gave about their home; returns the draft, missing fields and price advice.",
     "parameters_json_schema": _schema({
         "rent": {"type": "integer"}, "deposit": {"type": "integer"}, "bhk": {"type": "integer"},
         "locality": {"type": "string"}, "sqft": {"type": "integer"},
         "furnishing": {"type": "string", "enum": ["furnished", "semi", "unfurnished"]},
         "pets_allowed": {"type": "boolean"},
         "tenant_preference": {"type": "string", "enum": ["family", "bachelor", "any"]},
         "amenities": {"type": "array", "items": {"type": "string"}},
     })},
    {"name": "publish_listing", "description": "Publish the drafted listing once the owner confirms it.",
     "parameters_json_schema": _schema({"contact": {"type": "string", "description": "Phone or email the owner chose to share with tenants"}}, ["contact"])},
]


SILENCE_MS = int(os.getenv("STEPPY_SILENCE_MS", "450"))   # pause that ends the tenant's turn
# Proactive audio: Gemini may stay quiet when the speech isn't meant for it (someone else in the room,
# the TV). Vertex accepts it; affective dialog it refuses ("not yet supported"), so that stays off.
PROACTIVE = os.getenv("STEPPY_PROACTIVE", "1") != "0"


def live_config(session: Session, owner: bool = False):
    """The Live session config, shared by the app and the scripts.

    Low latency: automatic voice activity detection with high sensitivity and a short end-of-turn
    pause, and barge-in (the tenant's voice interrupts Steppy). Continuity: session resumption
    (reconnect into the same conversation) and a sliding context window (no length limit).
    """
    from google.genai import types
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=OWNER_SYSTEM if owner else SYSTEM,
        input_audio_transcription=types.AudioTranscriptionConfig(custom_vocabulary=VOCAB),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**t)
                                                 for t in (OWNER_TOOLS if owner else TOOLS)])],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=100, silence_duration_ms=SILENCE_MS),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS),
        session_resumption=types.SessionResumptionConfig(handle=session.resume_handle),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        proactivity=types.ProactivityConfig(proactive_audio=True) if PROACTIVE else None,
    )


class Bridge:
    def __init__(self, get_market, alerts=None, owners=None, commutes=None, sessions=None, guard_log=None,
                 allowed_origins: Optional[set] = None):
        self.get_market = get_market      # returns the current Market (reloaded when the snapshot changes)
        self.alerts = alerts
        self.owners = owners
        self.commutes = commutes
        self.sessions = sessions if sessions is not None else SessionStore()
        self.glog = guard.GuardLog(guard_log)
        self.allowed_origins = allowed_origins or set()
        self._open: dict[str, int] = {}   # open sockets per client address

    async def run(self, ws: WebSocket) -> None:
        headers = getattr(ws, "headers", None) or {}
        ip = getattr(getattr(ws, "client", None), "host", None) or "local"
        origin = headers.get("origin")
        if origin and not _origin_ok(origin, headers.get("host", ""), self.allowed_origins):
            log.warning("websocket refused: origin %s", origin)        # another site trying to use this one
            await ws.close(code=1008)
            return
        if not guard.LIMITER.allow(f"conn:{ip}", 30, 60) or self._open.get(ip, 0) >= MAX_SOCKETS_PER_IP:
            await ws.close(code=1013)
            return
        await ws.accept()
        self._open[ip] = self._open.get(ip, 0) + 1
        try:
            await self._run(ws)
        finally:
            self._open[ip] = max(0, self._open.get(ip, 1) - 1)

    async def _run(self, ws: WebSocket) -> None:
        role = "owner" if ws.query_params.get("role") == "owner" else "tenant"
        sid = ws.query_params.get("sid") or ""
        if sid and not guard.SID.match(sid):
            sid = ""                                                   # not ours: start fresh, keep nothing
        session = self.sessions.get(sid, role)
        resumed = session is not None
        if session is None:
            session = Session(self.get_market())
            session.role = role
            session.sid = sid or f"anon-{id(session)}"
            self.sessions.put(sid, session)
        elif session.market is not self.get_market():
            session.market, session._cache = self.get_market(), None
        session.owners = self.owners
        session.commutes = self.commutes
        await ws.send_text(json.dumps(session.state()))
        if resumed and session.role == "tenant" and session.last_ids:
            await ws.send_text(json.dumps(await asyncio.to_thread(session.picks_event)))
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not key and not use_vertex():
            await ws.send_text(json.dumps({"type": "mode", "mode": "offline",
                                           "note": "No GEMINI_API_KEY: typed text only, no voice."}))
            await self._offline(ws, session)
            return
        try:
            await self._live(ws, session, key, resumed)
        except WebSocketDisconnect:
            return
        except Exception as e:
            # Gemini refused or dropped the session (no credit, quota, network). Say why, then keep
            # this tenant going in typed mode on the same socket instead of closing and retrying.
            log.warning("live session failed: %s: %s", type(e).__name__, str(e)[:200])
            reason = _short_reason(e)
            try:
                await ws.send_text(json.dumps({"type": "mode", "mode": "offline",
                                               "note": f"Voice is unavailable ({reason}). Typing still works."}))
                await self._offline(ws, session)
            except Exception:
                return

    # ---------- voice, through Gemini Live ----------

    async def _live(self, ws: WebSocket, session: Session, key: str | None, resumed: bool = False) -> None:
        """Stream both ways. The browser socket is read by one task for the whole visit; Gemini
        sessions come and go underneath it. When Gemini says it's about to close (go_away) or the
        connection drops, we reconnect with the resumption handle into the same conversation;
        mic audio that arrives meanwhile waits in the inbox, so nothing the tenant says is lost."""
        from google.genai import types

        client = make_client(key)
        owner = session.role == "owner"
        inbox: asyncio.Queue = asyncio.Queue()
        # per-turn latency: said_at is when the tenant last spoke or typed; it is used up by Steppy's first sound
        clock = new_turn({}, start=False)

        async def read_browser():
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    await inbox.put(None)
                    return
                await inbox.put(msg)

        reader = asyncio.create_task(read_browser())
        primer = None
        if resumed and not session.resume_handle and session.recap():
            primer = ("(Carrying on an earlier conversation after a reconnect. " + session.recap()
                      + " Don't repeat yourself; wait for the tenant.)")
        reconnects = 0
        try:
            while True:
                t_connect = time.perf_counter()
                try:
                    live_cm = client.aio.live.connect(model=live_model(), config=live_config(session, owner))
                    live = await live_cm.__aenter__()
                except Exception as e:
                    if session.resume_handle:           # an expired handle: start fresh, with a recap
                        log.info("resume refused (%s); starting a fresh Gemini session", type(e).__name__)
                        session.resume_handle = None
                        primer = "(Reconnected. " + session.recap() + " Carry on; don't repeat yourself.)" if session.recap() else None
                        continue
                    raise
                try:
                    await ws.send_text(json.dumps({
                        "type": "mode", "mode": "live", "model": MODEL,
                        "backend": "vertex" if use_vertex() else "gemini-api",
                        "connect_ms": round((time.perf_counter() - t_connect) * 1000),
                        "resumed": bool(session.resume_handle) or reconnects > 0}))
                    if primer:   # context only: no reply is triggered
                        await live.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=primer)]),
                                                       turn_complete=False)
                        primer = None
                    pump = asyncio.create_task(self._browser_to_gemini(ws, live, session, inbox, clock))
                    recv = asyncio.create_task(self._gemini_to_browser(ws, live, session, clock))
                    done, _ = await asyncio.wait({pump, recv}, return_when=asyncio.FIRST_COMPLETED)
                    for t in (pump, recv):
                        if t not in done:
                            t.cancel()
                    excs = {t: t.exception() for t in done}      # read every result, so none is left unretrieved
                    for t, exc in excs.items():
                        if isinstance(exc, WebSocketDisconnect) or (t is pump and exc is None):
                            return                      # the tenant left
                        if exc is not None and not _reconnectable(exc):
                            raise exc
                finally:
                    try:
                        await live_cm.__aexit__(None, None, None)
                    except Exception:
                        pass
                reconnects += 1
                if reconnects > 20:
                    raise RuntimeError("too many reconnects")
                log.info("live session ended (go_away or drop); resuming with handle=%s", bool(session.resume_handle))
                if not session.resume_handle and session.recap():
                    primer = "(Reconnected. " + session.recap() + " Carry on; don't repeat yourself.)"
                await asyncio.sleep(0.05 if session.resume_handle else 0.3)
        finally:
            reader.cancel()

    async def _browser_to_gemini(self, ws, live, session: Session, inbox: asyncio.Queue, clock: dict) -> None:
        from google.genai import types
        while True:
            msg = await inbox.get()
            if msg is None:
                return
            if msg.get("bytes"):
                if len(msg["bytes"]) <= guard.MAX_AUDIO_FRAME:
                    await live.send_realtime_input(audio=types.Blob(data=msg["bytes"], mime_type="audio/pcm;rate=16000"))
                continue
            data = _parse(msg.get("text"))
            if data is None:
                continue
            kind = data.get("type")
            if kind in ("text", "remove", "apply", "card_action", "check", "save_brief", "owner_text", "publish"):
                if not guard.LIMITER.allow(f"msg:{session.sid}", 20, 30):
                    await self._say_plain(ws, "You're sending messages very quickly. Give me a moment to catch up.")
                    continue
                if session.turns >= MAX_TURNS:
                    await self._say_plain(ws, "We've covered a lot today, so I'm pausing here. Your search is saved on "
                                              "this page; come back any time and we'll pick it up.")
                    return
            if kind in ("text", "owner_text") and isinstance(data.get("text"), str) and data["text"].strip():
                g = guard.check_input(data["text"][:guard.MAX_TEXT], session.role)
                new_turn(clock, heard=g.text)
                await self._guard_in(ws, live, session, g)
                if session.role == "tenant" and not g.blocked:
                    await ws.send_text(json.dumps(session.hear(g.text) | {"type": "state"}))
                session.remember(g.text)
                await live.send_realtime_input(text=g.text)
            elif kind == "remove":
                if data.get("field") not in REMOVABLE:
                    continue
                await ws.send_text(json.dumps(session.remove(data["field"])))
                await ws.send_text(json.dumps(await asyncio.to_thread(session.picks_event)))
                new_turn(clock)
                await live.send_realtime_input(
                    text=f"(The tenant removed the '{data['field']}' filter on screen. "
                         f"Call search_homes and briefly say what changed.)")
            elif kind == "apply" and isinstance(data.get("change"), dict):
                label = _known_way_out(session, data["change"])
                if label is None:            # only the ways out Steppy offered can be applied
                    continue
                await asyncio.to_thread(lambda: run_tool(session, "update_brief", data["change"]))
                await ws.send_text(json.dumps(session.state()))
                await ws.send_text(json.dumps(await asyncio.to_thread(session.picks_event)))
                new_turn(clock)
                await live.send_realtime_input(
                    text=f"(The tenant tapped '{label}' on screen. "
                         f"Call search_homes and briefly present what fits now.)")
            elif kind == "mic_off":
                await live.send_realtime_input(audio_stream_end=True)
            elif kind == "hello":
                if session.turns == 0 and not session.greeted and not session.heard_all:
                    session.greeted = True     # once per conversation, and never after they've spoken
                    new_turn(clock)
                    await live.send_realtime_input(text=greeting_note(session.role))
            else:
                note = await self._common(ws, session, data)
                if note:  # tell Steppy what happened on screen, so it can say it
                    new_turn(clock)
                    await live.send_realtime_input(text=note)

    async def _gemini_to_browser(self, ws, live, session: Session, clock: dict) -> None:
        from google.genai import types
        while True:
            got = False
            async for resp in live.receive():
                got = True
                if resp.session_resumption_update and resp.session_resumption_update.new_handle:
                    session.resume_handle = resp.session_resumption_update.new_handle
                if resp.go_away is not None:
                    log.info("go_away: %s left", resp.go_away.time_left)
                    return                                    # reconnect with the handle
                sc = resp.server_content
                if sc:
                    if sc.input_transcription and sc.input_transcription.text:
                        chunk = sc.input_transcription.text
                        if clock["said_at"] is None:          # the tenant started a new turn
                            if clock["heard"]:
                                session.remember(clock["heard"])
                            new_turn(clock)
                        clock["said_at"] = time.perf_counter()
                        clock["heard"] = (clock["heard"] + " " + chunk).strip()
                        # Guard the turn so far: Gemini hears the audio directly, so the guard's note
                        # arrives as silent context while it is still forming its reply.
                        g = guard.check_input(clock["heard"], session.role)
                        new = [f for f in g.flags if f not in clock["flagged"]]
                        if new:
                            clock["flagged"] |= set(new)
                            await self._guard_in(ws, live, session, guard.InputCheck(g.text, new, g.blocked))
                        shown, _ = guard.redact(clock["heard"], session.role)
                        await ws.send_text(json.dumps({"type": "heard", "text": guard.redact(chunk, session.role)[0],
                                                       "full": shown}))
                        if session.role == "tenant":
                            await ws.send_text(json.dumps(session.hear(guard.redact(chunk)[0])))
                    if sc.model_turn:
                        for part in sc.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                if clock["said_at"] is not None:
                                    ms = round((time.perf_counter() - clock["said_at"]) * 1000)
                                    await ws.send_text(json.dumps({"type": "latency", "ms": ms, "tools": clock["tools"],
                                                                   "tool_ms": clock["tool_ms"]}))
                                    log.info("first audio %d ms after the tenant (tools %s, %d ms)", ms,
                                             clock["tools"], clock["tool_ms"])
                                    clock["said_at"] = None
                                await ws.send_bytes(part.inline_data.data)
                    if sc.output_transcription and sc.output_transcription.text:
                        clock["said"] += sc.output_transcription.text
                        await ws.send_text(json.dumps({"type": "steppy", "text": sc.output_transcription.text}))
                    if sc.interrupted:
                        await ws.send_text(json.dumps({"type": "interrupted"}))
                    if sc.turn_complete:
                        session.commit_words()
                        session.end_turn()
                        await ws.send_text(json.dumps(session.state()))
                        # A tool call ends a model turn before Steppy has said anything; the spoken
                        # reply follows. Only a turn that spoke is the end of Steppy's answer.
                        if clock["said_at"] is None or not clock["tools"]:
                            await ws.send_text(json.dumps({"type": "turn_done"}))
                            if clock["said"].strip():
                                session.turns += 1
                                await self._guard_out(ws, live, session, clock)
                if resp.tool_call:
                    calls = resp.tool_call.function_calls or []
                    for fc in calls:
                        await ws.send_text(json.dumps({"type": "tool", "name": fc.name}))
                    t0 = time.perf_counter()
                    # Tools run off the event loop, so audio keeps streaming both ways meanwhile.
                    results = await asyncio.gather(*(asyncio.to_thread(run_tool, session, fc.name, dict(fc.args or {}))
                                                     for fc in calls))
                    clock["tool_ms"] += round((time.perf_counter() - t0) * 1000)
                    clock["tools"] += [fc.name for fc in calls]
                    await live.send_tool_response(function_responses=[
                        types.FunctionResponse(id=fc.id, name=fc.name, response={"result": r})
                        for fc, r in zip(calls, results)])
                    for fc, result in zip(calls, results):
                        await self._tool_event(ws, session, fc, result)
                    if session.role == "tenant" and any(fc.name in BRIEF_TOOLS for fc in calls):
                        await ws.send_text(json.dumps(session.state()))
                        await ws.send_text(json.dumps(await asyncio.to_thread(session.picks_event)))
            if not got:
                raise ConnectionError("ConnectionClosed: the Live stream ended")

    async def _guard_in(self, ws, live, session: Session, g: "guard.InputCheck") -> None:
        """Log what the input guard found, tell the page, and give Gemini its silent notes."""
        if not g.flags:
            return
        for f in g.flags:
            self.glog.write(session.sid, "in", f)
        await ws.send_text(json.dumps({"type": "guard", "dir": "in", "flags": g.flags}))
        notes = g.notes()
        if notes and live is not None:
            from google.genai import types
            session.notes_sent = (session.notes_sent + notes)[-20:]
            await live.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=" ".join(notes))]),
                                           turn_complete=False)

    async def _guard_out(self, ws, live, session: Session, clock: dict) -> None:
        """Check what Steppy just said. One spoken correction per tenant turn, at most."""
        said, clock["said"] = clock["said"], ""
        issues = guard.check_output(said, [r for _, _, r in session.tool_log] + session.notes_sent,
                                    session.heard_all + [clock["heard"]])
        if not issues:
            return
        for i in issues:
            self.glog.write(session.sid, "out", i["kind"], i["said"])
        await ws.send_text(json.dumps({"type": "guard", "dir": "out", "issues": issues,
                                       "corrected": not clock["corrected"] and SELF_CORRECT}))
        if clock["corrected"] or not SELF_CORRECT:
            return
        clock["corrected"] = True
        await live.send_realtime_input(text=guard.correction_note(issues))

    async def _say_plain(self, ws, text: str) -> None:
        await ws.send_text(json.dumps({"type": "steppy", "text": text, "final": True}))
        await ws.send_text(json.dumps({"type": "turn_done"}))

    async def _tool_event(self, ws, session: Session, fc, result: dict) -> None:
        """Show on screen what a tool produced."""
        if fc.name == "open_listing" and result.get("opened"):
            await ws.send_text(json.dumps({"type": "open", "rank": (fc.args or {}).get("rank")}))
        elif fc.name == "draft_listing":
            await ws.send_text(json.dumps({"type": "draft", **result}))
        elif fc.name == "publish_listing" and result.get("published"):
            await ws.send_text(json.dumps({"type": "published", **result}))
        elif fc.name == "owner_questions" and "questions" in result:
            await ws.send_text(json.dumps({"type": "questions", **result}))
        elif fc.name == "ask_about_home" and result.get("not_on_listing"):
            q = await asyncio.to_thread(session.owner_questions, (fc.args or {}).get("rank"))
            if "questions" in q:
                await ws.send_text(json.dumps({"type": "questions", "quiet": True, **q}))
        elif fc.name == "negotiate" and "asking" in result:
            await ws.send_text(json.dumps({"type": "negotiation", "rank": (fc.args or {}).get("rank"), **result}))

    # ---------- offline: same tools, no model ----------

    async def _offline(self, ws: WebSocket, session: Session) -> None:
        try:
            while True:
                data = _parse(await ws.receive_text())
                if data is None:
                    continue
                if not guard.LIMITER.allow(f"msg:{session.sid}", 20, 30):
                    await self._say_plain(ws, "You're sending messages very quickly. Give me a moment to catch up.")
                    continue
                if data.get("type") in ("text", "owner_text") and isinstance(data.get("text"), str):
                    g = guard.check_input(data["text"][:guard.MAX_TEXT], session.role)
                    await self._guard_in(ws, None, session, g)
                    canned = offline_guard_reply(g)
                    if canned:
                        await self._say_plain(ws, canned)
                        continue
                    data["text"] = g.text
                if data.get("type") == "remove" and data.get("field") not in REMOVABLE:
                    continue
                if data.get("type") == "apply" and (not isinstance(data.get("change"), dict)
                                                    or _known_way_out(session, data["change"]) is None):
                    continue
                if data.get("type") == "text" and data.get("text"):
                    await ws.send_text(json.dumps(session.hear(data["text"])))
                    result = await asyncio.to_thread(session.update_brief)
                    session.end_turn()
                    await ws.send_text(json.dumps(session.state()))
                    await ws.send_text(json.dumps(session.picks_event()))
                    await ws.send_text(json.dumps({"type": "steppy", "text": offline_reply(result), "final": True}))
                    await ws.send_text(json.dumps({"type": "turn_done"}))
                elif data.get("type") == "remove":
                    await ws.send_text(json.dumps(session.remove(data["field"])))
                    await ws.send_text(json.dumps(session.picks_event()))
                elif data.get("type") == "apply" and isinstance(data.get("change"), dict):
                    result = await asyncio.to_thread(lambda: run_tool(session, "update_brief", data["change"]))
                    await ws.send_text(json.dumps(session.state()))
                    await ws.send_text(json.dumps(session.picks_event()))
                    await ws.send_text(json.dumps({"type": "steppy", "text": offline_reply(result), "final": True}))
                    await ws.send_text(json.dumps({"type": "turn_done"}))
                elif data.get("type") == "card_action":
                    rank = int(data.get("rank") or 0)
                    if data.get("action") == "questions":
                        r = await asyncio.to_thread(session.owner_questions, rank)
                        if "questions" in r:
                            await ws.send_text(json.dumps({"type": "questions", **r}))
                            text = f"{len(r['questions'])} questions for the owner are on screen. {r['how_to_reach']}"
                    else:
                        r = await asyncio.to_thread(session.negotiate, rank)
                        if "asking" in r:
                            await ws.send_text(json.dumps({"type": "negotiation", "rank": rank, **r}))
                            text = negotiation_reply(r)
                    if "error" in r:
                        text = r["error"]
                    await ws.send_text(json.dumps({"type": "steppy", "text": text, "final": True}))
                    await ws.send_text(json.dumps({"type": "turn_done"}))
                elif data.get("type") == "owner_text" and data.get("text"):
                    from .checker import extract
                    facts, _ = await asyncio.to_thread(extract, data["text"])
                    result = session.owner_update(facts)
                    await ws.send_text(json.dumps({"type": "draft", **result}))
                    await ws.send_text(json.dumps({"type": "steppy", "text": owner_reply(result), "final": True}))
                    await ws.send_text(json.dumps({"type": "turn_done"}))
                else:
                    note = await self._common(ws, session, data)
                    if note:
                        await ws.send_text(json.dumps({"type": "steppy", "text": note.strip("()"), "final": True}))
                        await ws.send_text(json.dumps({"type": "turn_done"}))
        except WebSocketDisconnect:
            return

    # ---------- actions that work the same with or without voice ----------

    async def _common(self, ws: WebSocket, session: Session, data: dict) -> str | None:
        """Handle a screen action. Returns a note for Steppy to say (or None)."""
        kind = data.get("type")
        if kind == "card_action" and session.role == "tenant":
            rank, act = int(data.get("rank") or 0), data.get("action")
            if act == "questions":
                q = await asyncio.to_thread(session.owner_questions, rank)
                if "questions" not in q:
                    return None
                _log(session, "owner_questions", {"rank": rank}, q)
                await ws.send_text(json.dumps({"type": "questions", **q}))
                return (f"(The tenant tapped 'What to ask the owner' on home {rank}. The tool listed {len(q['questions'])} "
                        f"questions, now on screen with a copy button. How to reach the owner: {q['how_to_reach']} "
                        "Tell them briefly; don't read the list unless asked.)")
            if act == "negotiate":
                n = await asyncio.to_thread(session.negotiate, rank)
                if "asking" not in n:
                    return None
                _log(session, "negotiate", {"rank": rank}, n)
                await ws.send_text(json.dumps({"type": "negotiation", "rank": rank, **n}))
                return ("(The tenant tapped 'Room on the rent?' on home " + str(rank) + ". Facts from the negotiate tool: "
                        + json.dumps(n, ensure_ascii=False)
                        + ". Coach them in two or three sentences using only these numbers. Never claim to know what "
                          "the owner will accept.)")
            return None
        if kind == "check" and isinstance(data.get("text"), str) and data["text"].strip():
            if not guard.LIMITER.allow(f"check:{session.sid}", 10, 300):
                return "(The tenant is checking many listings quickly. Ask them kindly to wait a minute.)"
            pasted = data["text"][:guard.MAX_PASTE]
            v = await asyncio.to_thread(session.check_listing, pasted)
            _log(session, "check_listing", {}, v)              # its numbers are grounded facts for the output guard
            session.remember(guard.redact(pasted, session.role)[0])   # and so are the pasted post's own numbers
            await ws.send_text(json.dumps({"type": "verdict", **v}))
            return ("(The tenant pasted a listing to check. Facts found by the tools: "
                    + json.dumps({k: v[k] for k in ("facts", "good", "watch", "flags", "brief", "area")
                                  if k in v}, ensure_ascii=False)
                    + ". Give a short spoken verdict using only these facts; lead with any red flag.)")
        if kind == "save_brief" and self.alerts is not None:
            if session.brief.is_empty():
                return "(The tenant tried to save a search, but nothing is chosen yet. Ask what they need.)"
            aid = self.alerts.save(session.brief, session.market,
                                   data.get("id") if guard.ALERT_ID.match(str(data.get("id") or "")) else None)
            await ws.send_text(json.dumps({"type": "saved", "id": aid}))
            return ("(The tenant saved this search. Tell them in one sentence that you'll show new homes "
                    "that fit when they come back.)")
        if kind == "publish" and session.role == "owner":
            result = session.owner_publish(str(data.get("contact", "")))
            await ws.send_text(json.dumps({"type": "published" if result.get("published") else "draft", **result}))
            if result.get("published"):
                return "(The owner tapped Publish and the listing is live on Steppy. Thank them briefly.)"
            return None
        if kind == "owner_text" and data.get("text") and session.role == "owner":
            return guard.check_input(str(data["text"])[:guard.MAX_TEXT], "owner").text
        return None


BRIEF_TOOLS = {"update_brief", "search_homes", "relax_brief"}
REMOVABLE = {"anchor", "localities", "exclude_localities", "bhk", "budget", "pets", "furnishing", "tenant",
             "owner_only", "nice", "max_commute_min"}
MAX_TURNS = int(os.getenv("STEPPY_MAX_TURNS", "200"))           # spoken replies per conversation (cost cap)
MAX_SOCKETS_PER_IP = int(os.getenv("STEPPY_MAX_SOCKETS_PER_IP", "6"))
SELF_CORRECT = os.getenv("STEPPY_SELF_CORRECT", "1") != "0"


def greeting_note(role: str = "tenant", hour: int | None = None) -> str:
    """What Steppy is told when the tenant first taps Talk: pick up like a broker answering the phone."""
    if hour is None:
        from datetime import datetime, timedelta, timezone
        hour = datetime.now(timezone(timedelta(hours=5, minutes=30))).hour      # Bengaluru time
    part = "morning" if 5 <= hour < 12 else "afternoon" if hour < 17 else "evening" if hour < 22 else "late night"
    who = ("a home owner who wants to list their home" if role == "owner"
           else "someone looking for a home to rent")
    return (f"(Steppy note: the call just connected; it's {part} in Bengaluru. They are {who} and haven't said "
            "anything yet. Pick up the way a friendly broker answers the phone: one short sentence that says "
            "you're Steppy, an AI broker for Bengaluru rentals, then one easy opening question. Vary the wording; "
            "no list of what you can do.)")


def new_turn(clock: dict, heard: str = "", start: bool = True) -> dict:
    """Start a tenant turn on the clock: latency (from now), tools, guard state, what was heard and said."""
    clock.update(said_at=time.perf_counter() if start else None, tools=[], tool_ms=0, heard=heard, said="",
                 flagged=set(), corrected=False)
    return clock


def _parse(text) -> Optional[dict]:
    """A browser message: JSON object, bounded in size; anything else is ignored."""
    if not isinstance(text, str) or len(text) > guard.MAX_PASTE + 2000:
        return None
    try:
        d = json.loads(text)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def _known_way_out(session: Session, change: dict) -> Optional[str]:
    """The label of a way out Steppy offered for this brief, if `change` is one of them."""
    for o in session.market.relax(session.brief):
        if o.get("change") == change:
            return o.get("label")
    return None


def _origin_ok(origin: str, host: str, allowed: set) -> bool:
    from urllib.parse import urlparse
    o = urlparse(origin)
    return o.netloc == host or origin in allowed


OFFLINE_GUARD = {
    "crisis": ("I'm really sorry you're going through this. You don't have to handle it alone: Tele-MANAS, India's "
               "free 24-hour mental health helpline, is at 14416. I'm here for the home search whenever you're ready."),
    "injection": "Ha, I'll stay Steppy, I'm afraid. So, what kind of home are you after?",
    "off_topic": "That one's not really my thing, I'm afraid; I'm all about homes to rent in Bengaluru. Where are you hoping to live?",
    "medical": ("Oh no, sorry you're unwell. I'm no doctor, so a doctor or pharmacist is the one to ask. Rest up, and "
                "I'll be here for the house hunt when you feel better."),
    "buying": "I only do rentals, not buying. Happy to find you a place to rent, though!",
    "discrimination": ("I don't pick homes by religion, caste or community, for anyone. I can go by area, budget, size, "
                       "commute, pets, furnishing, and family or bachelor."),
    "abuse": "Sorry, that's annoying. Tell me what isn't working and I'll try it a different way.",
    "fabricate": "I can only tell you what the listing or the market data shows. Want me to check something specific?",
}


def offline_guard_reply(g: "guard.InputCheck") -> Optional[str]:
    """Typed mode has no model, so flagged messages get a fixed, kind reply instead of a search."""
    for f in ("crisis", "injection", "discrimination", "abuse", "fabricate"):
        if f in g.flags:
            return OFFLINE_GUARD[f]
    for f in g.flags:
        if f.startswith("off_topic:"):
            kind = f.split(":", 1)[1]
            return OFFLINE_GUARD[kind] if kind in ("buying", "medical") else OFFLINE_GUARD["off_topic"]
    return None


class SessionStore:
    """Conversations by browser session id, so a dropped socket or a page reload carries on
    with the same brief, homes and owner questions (and the same Gemini conversation)."""

    def __init__(self, ttl_s: int = 3 * 3600):
        self.ttl = ttl_s
        self._d: dict[str, tuple[float, Session]] = {}

    def get(self, sid: str, role: str):
        if not sid:
            return None
        hit = self._d.get(f"{role}:{sid}")
        if hit and time.time() - hit[0] < self.ttl:
            self._d[f"{role}:{sid}"] = (time.time(), hit[1])
            return hit[1]
        return None

    def put(self, sid: str, session: Session) -> None:
        if not sid:
            return
        now = time.time()
        self._d = {k: v for k, v in self._d.items() if now - v[0] < self.ttl}
        self._d[f"{session.role}:{sid}"] = (now, session)


def _reconnectable(e: BaseException) -> bool:
    """A dropped or expiring Gemini connection (resume it), as opposed to a refusal (fall back)."""
    s = f"{type(e).__name__} {e}".lower()
    if any(x in s for x in ("1007", "1008", "permission", "billing", "credits", "quota", "api key", "not found", "invalid")):
        return False
    return any(x in s for x in ("connectionclosed", "1000", "1001", "1006", "1011", "going away", "timeout",
                                "deadline", "connection reset", "unavailable"))


def _short_reason(e: Exception) -> str:
    s = str(e).lower()
    if "credits are depleted" in s or "billing" in s:
        return "the Gemini project is out of prepaid credit"
    if "has not been used in project" in s or "is disabled" in s:
        return "the Vertex AI API is not enabled on the Google Cloud project"
    if "quota" in s or "429" in s or "resource_exhausted" in s:
        return "Gemini quota reached"
    if "404" in s:
        return "Live endpoint or model not found"
    if "401" in s or "403" in s or "permission" in s or "api key" in s:
        return "the Gemini key was refused"
    return type(e).__name__


def use_vertex() -> bool:
    return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true")


def make_client(key: str | None):
    """Pick the backend.

    - Vertex AI (GOOGLE_GENAI_USE_VERTEXAI=true): billed to the Google Cloud project, so Cloud
      credits apply. With GOOGLE_CLOUD_PROJECT set it uses local Google credentials (ADC);
      otherwise it uses the API key in express mode.
    - Gemini API (default): the Live endpoint lives under v1beta; the SDK defaults to v1 (404).
    """
    from google import genai
    from google.genai import types
    if use_vertex():
        project = os.getenv("GOOGLE_CLOUD_PROJECT")
        if project:
            return genai.Client(vertexai=True, project=project,
                                location=os.getenv("GOOGLE_CLOUD_LOCATION", "asia-south1"))
        # Express mode (API key): Live needs the region's own endpoint plus a full model path
        loc = os.getenv("VERTEX_LOCATION", "asia-south1")
        base = "https://aiplatform.googleapis.com/" if loc == "global" else f"https://{loc}-aiplatform.googleapis.com/"
        return genai.Client(vertexai=True, api_key=os.getenv("VERTEX_API_KEY") or key,
                            http_options=types.HttpOptions(base_url=base))
    return genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1beta"))


def live_model() -> str:
    """The model name to connect to. Vertex express mode needs the full resource path."""
    if use_vertex() and not os.getenv("GOOGLE_CLOUD_PROJECT") and os.getenv("VERTEX_PROJECT"):
        loc = os.getenv("VERTEX_LOCATION", "asia-south1")
        return f"projects/{os.environ['VERTEX_PROJECT']}/locations/{loc}/publishers/google/models/{MODEL}"
    return MODEL


def _log(session: Session, name: str, args: dict, result: dict) -> None:
    session.tool_log = (session.tool_log + [(name, args, result)])[-80:]


def run_tool(session: Session, name: str, args: dict) -> dict:
    args, notes = guard.clean_tool_args(name, args)
    result = _run_tool(session, name, args)
    if notes:
        result = {**result, "argument_notes": notes}
    _log(session, name, args, result)
    return result


def _run_tool(session: Session, name: str, args: dict) -> dict:
    try:
        if name == "update_brief":
            return session.update_brief(**args)
        if name == "search_homes":
            return session.search_homes()
        if name == "relax_brief":
            return session.relax_brief()
        if name == "listing_fact":
            return session.listing_fact(rank=args.get("rank"), field=args.get("field", ""))
        if name == "compare_homes":
            return session.compare_homes([int(r) for r in args.get("ranks", [])])
        if name == "area_market":
            return session.area_market(args.get("locality", ""), args.get("bhk"))
        if name == "open_listing":
            return session.open_listing(int(args.get("rank", 0)))
        if name == "ask_about_home":
            return session.ask_about_home(rank=args.get("rank"), question=str(args.get("question", "")))
        if name == "owner_questions":
            return session.owner_questions(rank=args.get("rank"))
        if name == "negotiate":
            return session.negotiate(rank=args.get("rank"))
        if name == "draft_listing":
            return session.owner_update(args)
        if name == "publish_listing":
            return session.owner_publish(str(args.get("contact", "")))
        return {"error": f"unknown tool {name}"}
    except Exception as e:  # a tool error goes back to the model, not into the void
        log.exception("tool %s failed", name)
        return {"error": f"{type(e).__name__}: {e}"}


def owner_reply(r: dict) -> str:
    """Offline reply to an owner, from the draft result only."""
    if r.get("missing"):
        return "Got it. I still need: " + ", ".join(r["missing"]) + "."
    a, d = r.get("advice", {}), r["draft"]
    line = f"Your {d['title']} at ₹{d['rent']:,} is ready."
    if a.get("position"):
        line += f" {a['position']}."
    if a.get("renters_report_paying"):
        line += f" Renters there report paying about ₹{a['renters_report_paying']:,}."
    return line + " How should tenants reach you?"


def negotiation_reply(r: dict) -> str:
    """Offline coaching line, from the negotiate result only."""
    if r.get("suggested_opening_offer"):
        line = (f"There's {r['room_to_negotiate']} room. You could open at ₹{r['suggested_opening_offer']:,} "
                f"and aim to settle near ₹{r['reasonable_to_settle_near']:,}.")
    else:
        line = "The rent looks fair for the area, so negotiate on the deposit and maintenance instead."
    return line + " The numbers behind it are on screen."


def offline_reply(r: dict) -> str:
    """A plain reply from tool output, for offline mode. Every number comes from `r`."""
    if not r["brief"]:
        return "Tell me where you work or want to live, and roughly what rent."
    if r["count"] == 0:
        ways = r.get("ways_out") or []
        if ways:
            return "Nothing fits that yet. You could " + " or ".join(w["say"] + f" ({w['homes']})" for w in ways[:2]) + "."
        return "Nothing fits that yet. Try loosening one thing."
    top = r["top"][0]
    line = f"{r['count']} homes fit. The best is a {top['home']}"
    if top["reasons"]:
        line += f": {top['reasons'][0]}"
    return line + "."
