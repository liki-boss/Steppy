"""Steppy in Streamlit: talk or type to a Bengaluru rental broker, turn by turn.

    .venv/Scripts/streamlit run streamlit_app.py

Each turn goes through the same voice bridge as the web page (steppy/turn.py), so the tools,
guardrails, grounding checks and negotiation coaching are identical. Gemini Live speaks the reply;
the page shows the transcript as it's spoken and plays the audio. Without Gemini credentials it runs
in typed mode, with replies built from the same search.

For a real-time phone-call feel (barge-in, speech streamed as it's generated), run the web app:
    .venv/Scripts/uvicorn steppy.server:app --port 8080
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent

# Streamlit Community Cloud keeps keys in st.secrets; the app reads them as environment variables.
try:
    for k, v in st.secrets.items():
        if isinstance(v, str):
            os.environ.setdefault(k, v)
except Exception:
    pass

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from steppy import rent_index  # noqa: E402
from steppy.commute import Commutes  # noqa: E402
from steppy.listings import download_snapshot, load_snapshot  # noqa: E402
from steppy.live import SessionStore, use_vertex  # noqa: E402
from steppy.search import Market  # noqa: E402
from steppy.server import snapshot_path  # noqa: E402
from steppy.turn import play_turn, wav_to_pcm16k  # noqa: E402

TOOL_STATUS = {
    "update_brief": "Searching listings…", "search_homes": "Searching listings…", "relax_brief": "Looking for ways out…",
    "listing_fact": "Checking the listing…", "ask_about_home": "Checking the listing…", "compare_homes": "Comparing…",
    "area_market": "Checking the area…", "negotiate": "Checking the market…", "owner_questions": "Preparing questions…",
    "open_listing": "Opening the listing…",
}
PORTALS = {"magicbricks": "MagicBricks", "99acres": "99acres", "housing": "Housing.com", "facebook": "Facebook group",
           "owner": "Listed on Steppy", "sample": "Sample listing"}
FURNISHING = {"furnished": "furnished", "semi": "semi-furnished", "unfurnished": "unfurnished"}
ROOM = {"good": "Good room to negotiate", "some": "Some room to negotiate", "little": "Little room on the rent"}

st.set_page_config(page_title="Steppy · Bengaluru rentals by voice", page_icon="🏠", layout="wide")
st.markdown("""<style>
  .block-container {padding-top: 1.6rem;}
  .you {font-family: Georgia, serif; font-style: italic;}
  .why-good {color: #1d7a46;} .why-meh {color: #8a6d1d;}
  .rent {font-weight: 700; color: #E8492F; float: right;}
  .kicker {text-transform: uppercase; letter-spacing: .06em; font-size: .72rem; color: #888;}
  .facts {font-size: .86rem; line-height: 1.5; margin: .2rem 0 .5rem;}
  .muted {color: #888;}
  .say {font-family: Georgia, serif; font-style: italic; border-left: 3px solid #E8492F; padding-left: .7rem;}
</style>""", unsafe_allow_html=True)


# ---------- shared, loaded once per server ----------

@st.cache_resource(ttl=6 * 3600)
def market() -> Market:
    # On Streamlit Cloud the real listings live in a private store (they aren't in the public repo):
    # STEPPY_SNAPSHOT_URL (+ STEPPY_SNAPSHOT_TOKEN) in secrets. Re-fetched every 6 hours; if the
    # fetch fails, the last good copy, or the sample homes, stay in use.
    if os.getenv("STEPPY_SNAPSHOT_URL"):
        ok = download_snapshot(os.environ["STEPPY_SNAPSHOT_URL"], ROOT / "data" / "snapshot.json",
                               os.getenv("STEPPY_SNAPSHOT_TOKEN"))
        print(f"steppy: listings download {'ok' if ok else 'FAILED, using the copy on disk or sample homes'}")
    path = snapshot_path()
    listings, meta = load_snapshot(path)
    m = Market(listings, paid_index=rent_index.load(ROOT / "data"))
    m.meta = {"file": path.name, **meta}
    return m


@st.cache_resource
def store() -> SessionStore:
    return SessionStore()          # conversations by tab session id (brief, homes, Gemini memory)


@st.cache_resource
def commutes() -> Commutes:
    return Commutes(ROOT / "data" / "commute_cache.json")


def voice_available() -> bool:
    return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or use_vertex())


# ---------- this tab ----------

ss = st.session_state
if "sid" not in ss:
    ss.sid = "st-" + uuid.uuid4().hex[:24]
    ss.messages = []          # {"role": "user"|"assistant", "text": str, "audio": bytes|None}
    ss.state, ss.picks, ss.panel = None, None, None
    ss.mode, ss.latency, ss.play_last = "", None, False
    ss.mic_key, ss.last_mic = 0, None


def take(turn) -> None:
    """Keep what the turn changed on screen."""
    for ev in turn.events:
        k = ev.get("type")
        if k == "state":
            ss.state = ev
        elif k == "picks":
            ss.picks = ev
        elif k in ("questions", "negotiation", "verdict"):
            if not (k == "questions" and ev.get("quiet") and ss.panel and ss.panel.get("type") == "negotiation"):
                ss.panel = ev
        elif k == "latency":
            ss.latency = ev
        elif k == "mode":
            ss.mode = ev["mode"]


def ask(sends: list, label: str | None) -> None:
    """Queue a turn and redraw. The conversation column plays it after the messages already there,
    so what you said and Steppy's reply appear in order, wherever the button was."""
    ss.pending = (sends, label)
    st.rerun()


def run(sends: list, label: str | None) -> None:
    """Play one turn, showing Steppy's words as they're spoken."""
    if label:
        ss.messages.append({"role": "user", "text": label, "audio": None})
        with st.chat_message("user"):
            you = st.empty()
            you.markdown(f'<span class="you">{html.escape(label)}</span>', unsafe_allow_html=True)
    else:
        you = None
    with st.chat_message("assistant", avatar="🏠"):
        status, words = st.empty(), st.empty()
        status.caption("Connecting…")
        live = {"said": "", "heard": ""}

        def on_event(turn, ev):
            k = ev.get("type")
            if k == "tool":
                status.caption(TOOL_STATUS.get(ev.get("name"), "Working…"))
            elif k == "heard" and you is not None:
                live["heard"] = ev.get("full") or live["heard"]
                you.markdown(f'<span class="you">{html.escape(live["heard"])}</span>', unsafe_allow_html=True)
            elif k == "steppy":
                live["said"] = ev["text"] if ev.get("final") else live["said"] + ev.get("text", "")
                status.caption("Speaking…")
                words.markdown(" ".join(live["said"].split()))

        turn = asyncio.run(play_turn(market, store(), ss.sid, sends, commutes=commutes(), on_event=on_event))
    take(turn)
    if you is not None and turn.heard:
        ss.messages[-1]["text"] = turn.heard
    if turn.said:
        ss.messages.append({"role": "assistant", "text": turn.said,
                            "audio": turn.wav() if turn.audio and ss.get("voice_on", True) else None})
        ss.play_last = True
    st.rerun()


def listing_says(f: dict) -> None:
    """The listing's own facts on a home card, and the everyday things it doesn't mention."""
    e = html.escape
    out = []
    if f.get("key"):
        out.append(f'<div>{e(" · ".join(f["key"]))}</div>')
    rows = f.get("rows", {})
    for k, icon, name in (("water", "🚰", "Water"), ("power", "🔌", "Power"), ("maintenance", "🧾", "Maintenance"),
                          ("parking", "🚗", "Parking")):
        if rows.get(k):
            out.append(f'<div>{icon} <b>{name}:</b> {e(", ".join(rows[k]))}</div>')
    if f.get("rules"):
        out.append(f'<div>🏷️ {e(", ".join(f["rules"]))}</div>')
    am = f.get("amenities", [])
    if am:
        more = f" +{len(am) - 6} more" if len(am) > 6 else ""
        out.append(f'<div>🏢 <b>Amenities:</b> {e(", ".join(am[:6]))}<span class="muted">{e(more)}</span></div>')
    if f.get("missing"):
        out.append(f'<div class="muted">Not on the listing: {e(", ".join(f["missing"]))}. Ask the owner.</div>')
    if out:
        st.markdown(f'<div class="facts">{"".join(out)}</div>', unsafe_allow_html=True)
    if len(am) > 6:
        with st.expander(f"All {len(am)} amenities"):
            st.write(", ".join(am))


# ---------- sidebar: what Steppy has written down ----------

m = market()
with st.sidebar:
    st.markdown("## Steppy")
    st.caption("A rental broker for Bengaluru that you talk to. Gemini talks; plain code decides the facts.")
    s = ss.state
    if s and s["chips"]:
        st.metric("Homes that fit", f"{s['count']:,}", help=f"out of {s['total']:,} Bengaluru rentals")
        if len(s.get("trail", [])) > 1:
            st.caption(" → ".join(f"{n:,}" for n in s["trail"]))
        st.markdown('<div class="kicker">What Steppy has written down · tap to remove</div>', unsafe_allow_html=True)
        for c in s["chips"]:
            label = c["label"] + (" (nice to have)" if c.get("kind") == "nice" else "")
            if st.button(f"✕ {label}", key=f"chip-{c['field']}-{c['label']}"):
                ask([{"type": "remove", "field": c["field"]}], None)
    else:
        st.metric("Bengaluru rentals", f"{len(m.listings):,}")
        st.caption("Tell Steppy where you work, how many bedrooms and roughly what rent.")
    st.divider()
    ss.voice_on = st.toggle("Spoken replies", value=ss.get("voice_on", True), disabled=not voice_available())
    mode = ss.mode or ("live" if voice_available() else "offline")
    st.caption(("🟢 Gemini Live voice" if mode == "live" else "⌨️ Typed mode: no Gemini credentials, replies come from the search")
               + (f" · last reply {ss.latency['ms'] / 1000:.1f} s" if ss.latency else ""))
    if st.button("New conversation"):
        for k in list(ss.keys()):
            del ss[k]
        st.rerun()
    sample = "sample" in m.meta.get("file", "") or "SYNTHETIC" in str(m.meta.get("note", ""))
    st.caption("Sample data: these homes are generated, not real listings." if sample else
               "Listings from MagicBricks, 99acres, Housing.com and public Facebook groups via third-party data "
               "providers. Steppy keeps facts and a link, never names or numbers.")


# ---------- main: the conversation, and the homes ----------

talk, homes = st.columns([3, 2], gap="large")

with homes:
    p = ss.picks
    if p and (p.get("homes") or p.get("ways_out")):
        n = len(p["homes"])
        st.subheader(["Nothing fits yet.", "One fits.", "Two fit.", "Three fit."][min(n, 3)])
        st.caption("Ranked by commute, budget and what you asked for." if n else "These changes bring homes back:")
        for i, h in enumerate(p["homes"], 1):
            with st.container(border=True):
                place = h["place"] if h.get("place") and h["place"] != h["locality"] else None
                bhk = "1RK" if h["bhk"] == 0 else f"{h['bhk']}BHK"
                name = html.escape(f'{bhk} · {place + ", " if place else ""}{h["locality"]}')
                st.markdown(f'<b>{name}</b> <span class="rent">₹{h["rent"]:,}</span>', unsafe_allow_html=True)
                why = [f'<span class="why-good">{html.escape(r)}</span>' for r in h.get("reasons", [])]
                why += [f'<span class="why-meh">{html.escape(t)}</span>' for t in h.get("tradeoffs", [])]
                if why:
                    st.markdown(" · ".join(why), unsafe_allow_html=True)
                src = PORTALS.get(h.get("source", ""), h.get("source", ""))
                if h.get("posted_at"):
                    try:
                        days = (datetime.now(timezone.utc) - datetime.fromisoformat(h["posted_at"]).astimezone(timezone.utc)).days
                        src += f" · {'today' if days <= 0 else f'{days} days ago'}"
                    except ValueError:
                        pass
                st.caption(src + (f" · {FURNISHING.get(h['furnishing'], h['furnishing'])}" if h.get("furnishing") else ""))
                listing_says(h.get("listing_says") or {})
                portal = PORTALS.get(h.get("source", ""), "the portal")
                if h.get("source_url"):
                    st.link_button(f"Contact the owner on {portal} ↗", h["source_url"], type="primary", width="stretch",
                                   help="Opens the original listing, where the portal shows the owner's or agent's number.")
                elif h.get("source") == "sample":
                    st.caption("Sample home: there's no real listing to contact.")
                a, b = st.columns(2)
                if a.button("Questions to ask", key=f"q{i}-{h['id']}", width="stretch"):
                    ask([{"type": "card_action", "action": "questions", "rank": i}], f"What should I ask the owner of home {i}?")
                if b.button("Room on the rent?", key=f"n{i}-{h['id']}", width="stretch"):
                    ask([{"type": "card_action", "action": "negotiate", "rank": i}], f"Is there room on the rent for home {i}?")
        for w in p.get("ways_out", []):
            homes_n = f"{w['count']} home{'s' if w['count'] != 1 else ''}"
            if st.button(f"{w['label'][:1].upper()}{w['label'][1:]}  ·  {homes_n}", key=f"w-{w['label']}"):
                ask([{"type": "apply", "change": w["change"], "label": w["label"]}], w["label"][:1].upper() + w["label"][1:])
    else:
        st.subheader("Tell Steppy what you need.")
        st.caption("Where you work, how many bedrooms, roughly what rent. Say it the way you would to a friend.")

    q = ss.panel
    if q and q.get("type") == "questions":
        with st.container(border=True):
            st.markdown(f'<div class="kicker">Ask the owner · {html.escape(q["home"])}</div>', unsafe_allow_html=True)
            st.markdown("\n".join(f"{i}. {x}" for i, x in enumerate(q["questions"], 1)))
            st.caption(q["how_to_reach"])
            st.code(q["message"], language=None)
    elif q and q.get("type") == "negotiation":
        with st.container(border=True):
            st.markdown(f'<div class="kicker">Negotiating · {html.escape(q["home"])}</div>', unsafe_allow_html=True)
            st.markdown(f"#### {ROOM.get(q.get('room_to_negotiate'), '')}")
            if q.get("suggested_opening_offer"):
                x, y, z = st.columns(3)
                x.metric("Open at", f"₹{q['suggested_opening_offer']:,}")
                y.metric("Settle near", f"₹{q['reasonable_to_settle_near']:,}")
                z.metric("Asking", f"₹{q['asking']:,}")
            st.markdown("\n".join(f"- {e['fact']} *({e['source']})*" for e in q.get("evidence", [])))
            if q.get("levers"):
                st.markdown("**Other levers**\n" + "\n".join(f"- {x}" for x in q["levers"]))
            st.markdown(f'<div class="say">“{html.escape(q["say_to_owner"])}”</div>', unsafe_allow_html=True)
            st.caption(q.get("careful", "") + (" " + q["thin_data"] if q.get("thin_data") else ""))
    elif q and q.get("type") == "verdict":
        with st.container(border=True):
            f = q.get("facts") or {}
            st.markdown("#### " + ("Not a home on offer" if f.get("is_rental_offer") is False else " · ".join(
                str(v) for v in [f"{f['bhk']}BHK" if f.get("bhk") is not None else None, q.get("area") or f.get("locality"),
                                 f"₹{f['rent']:,}" if f.get("rent") else None] if v) or "Listing checked"))
            for x in q.get("flags", []):
                st.markdown(f"🚩 {x}")
            for x in q.get("watch", []):
                st.markdown(f"⚠️ {x}")
            for x in q.get("good", []):
                st.markdown(f"✅ {x}")

    with st.expander("Check a listing you found"):
        post = st.text_area("Paste the post", height=120, max_chars=6000,
                            placeholder="2BHK in HSR Layout, 32k, semi-furnished, owner abroad, pay token on GPay to block…")
        if st.button("Check it", disabled=not post.strip()):
            ask([{"type": "check", "text": post}], "(pasted a listing to check)")

with talk:
    if not ss.messages:
        with st.chat_message("assistant", avatar="🏠"):
            st.markdown("Hi! I'm **Steppy**, an AI broker for Bengaluru rentals. Tell me where you'll be working, "
                        "how many bedrooms you need and roughly what rent, by typing or with the mic.")
        if voice_available() and st.button("📞 Start the call", type="primary"):
            ask([{"type": "hello"}], None)
    for i, msg in enumerate(ss.messages):
        with st.chat_message(msg["role"], avatar="🏠" if msg["role"] == "assistant" else None):
            if msg["role"] == "user":
                st.markdown(f'<span class="you">{html.escape(msg["text"])}</span>', unsafe_allow_html=True)
            else:
                st.markdown(msg["text"])
            if msg.get("audio"):
                last = i == len(ss.messages) - 1
                st.audio(msg["audio"], format="audio/wav", autoplay=last and ss.play_last)
    ss.play_last = False

    if ss.get("pending"):                 # a turn asked for by a button, the mic or the chat box
        sends, label = ss.pop("pending")
        run(sends, label)

    if voice_available():
        rec = st.audio_input("Or say it", key=f"mic-{ss.mic_key}")
        if rec is not None:
            data = rec.getvalue()
            digest = hashlib.sha1(data).hexdigest()
            if digest != ss.last_mic:
                ss.last_mic, ss.mic_key = digest, ss.mic_key + 1
                ask([wav_to_pcm16k(data)], "🎙️ …")

typed = st.chat_input("Type to Steppy: 1BHK near Embassy Tech Village under 25k")
if typed:
    ask([{"type": "text", "text": typed[:1500]}], typed[:1500])
