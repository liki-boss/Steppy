"""Steppy as an ADK agent: a relocation desk for Gemini Enterprise.

HR teams add this agent to their Gemini Enterprise app (agent gallery). New joiners moving to
Bengaluru ask it, in text, for homes near the office. It is the same Steppy as the voice app:
the same tenant brief, search, ranking, ways out, deal checker and facts. Gemini talks; the tools
decide what is true.

Run locally:   .venv/Scripts/adk web        (from the steppy-broker folder, pick "steppy_agent")
Chat script:   .venv/Scripts/python scripts/agent_chat.py
Deploy:        scripts/deploy_agent_engine.py, then register in Gemini Enterprise (see README)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
# Vertex AI express mode with the service-account-bound key (billed to the Cloud project).
if os.getenv("VERTEX_API_KEY") and not os.getenv("GOOGLE_CLOUD_PROJECT") and not os.getenv("STEPPY_USE_ADC"):
    os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
    os.environ["GOOGLE_API_KEY"] = os.environ["VERTEX_API_KEY"]
    os.environ.pop("GEMINI_API_KEY", None)  # one key only, so the SDK doesn't pick the wrong one

from google.adk.agents import Agent  # noqa: E402
from google.adk.tools import ToolContext  # noqa: E402

from steppy import rent_index  # noqa: E402
from steppy.commute import Commutes  # noqa: E402
from steppy.guard import SCOPE, TONE  # noqa: E402
from steppy.listings import load_snapshot  # noqa: E402
from steppy.model import Brief  # noqa: E402
from steppy.owners import OwnerListings  # noqa: E402
from steppy.sample_data import generate  # noqa: E402
from steppy.search import Market  # noqa: E402
from steppy.session import Session  # noqa: E402

DATA = Path(os.getenv("STEPPY_DATA", ROOT / "data"))
COMPANY = os.getenv("STEPPY_COMPANY", "your company")


def _load_market() -> Market:
    snap = DATA / "snapshot.json"
    listings = load_snapshot(snap)[0] if snap.exists() else generate()
    owners = OwnerListings(DATA / "owner_listings.json").listings()
    return Market(owners + listings, paid_index=rent_index.load(DATA))


MARKET = _load_market()
COMMUTES = Commutes(DATA / "commute_cache.json")


# ---------- session state <-> Steppy Session ----------

def _session(ctx: ToolContext) -> Session:
    s = Session(MARKET)
    st = ctx.state
    if st.get("brief"):
        s.brief = Brief.from_dict(st["brief"])
    s.last_ids = list(st.get("last_ids") or [])
    s.trail = list(st.get("trail") or [len(MARKET.listings)])
    s.owner_qs = {k: list(v) for k, v in (st.get("owner_qs") or {}).items()}
    s.commutes = COMMUTES
    # The employee's own words: the word reader wins on numbers, BHK and areas.
    uc = getattr(ctx, "user_content", None)
    if uc and uc.parts:
        s.turn_text = " ".join(p.text for p in uc.parts if getattr(p, "text", None))
    return s


def _save(ctx: ToolContext, s: Session) -> None:
    ctx.state["brief"] = s.brief.to_dict()
    ctx.state["last_ids"] = s.last_ids
    ctx.state["trail"] = s.trail[-8:]
    ctx.state["owner_qs"] = s.owner_qs


def _with_links(result: dict) -> dict:
    """Text chat can show links: add each home's original listing link."""
    for t in result.get("top", []):
        l = MARKET.by_id.get(t["id"])
        if l is not None:
            t["link"] = l.source_url
            t["portal"] = l.source
    return result


# ---------- tools ----------

def update_brief(tool_context: ToolContext,
                 bhk: Optional[list[int]] = None, budget: Optional[int] = None,
                 budget_flexible: Optional[bool] = None, localities: Optional[list[str]] = None,
                 exclude_localities: Optional[list[str]] = None, workplace: Optional[str] = None,
                 max_commute_min: Optional[int] = None, pets: Optional[bool] = None,
                 furnishing: Optional[str] = None, furnishing_must: Optional[bool] = None,
                 tenant: Optional[str] = None, owner_only: Optional[bool] = None,
                 nice_to_have: Optional[list[str]] = None, remove: Optional[list[str]] = None) -> dict:
    """Record what the employee wants (only fields they just mentioned), then search.

    Args:
        bhk: Bedrooms wanted; 0 means 1RK/studio.
        budget: Monthly rent in rupees, e.g. 25000.
        budget_flexible: True when they said around/about.
        localities: Bengaluru areas they want.
        exclude_localities: Areas they don't want.
        workplace: Office, tech park or landmark they commute to, e.g. "Embassy Tech Village".
        max_commute_min: Longest commute they accept, in minutes.
        pets: True if they have a pet (pets must be allowed).
        furnishing: "furnished", "semi" or "unfurnished".
        furnishing_must: False if furnishing is only a nice-to-have.
        tenant: "family" or "bachelor".
        owner_only: Only homes listed by owners (no brokerage).
        nice_to_have: Extras that only affect ranking: parking, gym, balcony, quiet.
        remove: Preferences they dropped, by field name.

    Returns:
        count, total, the top three homes with reasons, trade-offs and links, ways_out when
        few fit, usual_rent and renters_report_paying for the area.
    """
    s = _session(tool_context)
    args = {k: v for k, v in dict(
        bhk=bhk, budget=budget, budget_flexible=budget_flexible, localities=localities,
        exclude_localities=exclude_localities, workplace=workplace, max_commute_min=max_commute_min,
        pets=pets, furnishing=furnishing, furnishing_must=furnishing_must, tenant=tenant,
        owner_only=owner_only, nice_to_have=nice_to_have, remove=remove).items() if v is not None}
    out = s.update_brief(**args)
    _save(tool_context, s)
    return _with_links(out)


def search_homes(tool_context: ToolContext) -> dict:
    """Search again with the current brief. Returns the same shape as update_brief."""
    s = _session(tool_context)
    out = s.search_homes()
    _save(tool_context, s)
    return _with_links(out)


def relax_brief(tool_context: ToolContext) -> dict:
    """Single changes to the brief that bring homes back, with how many homes each brings."""
    return _session(tool_context).relax_brief()


def listing_fact(rank: int, field: str, tool_context: ToolContext) -> dict:
    """One field of a home just shown (rank 1-3): rent, deposit, furnishing, pets, sqft, listed_by,
    posted_at, commute. For any other question about a home, use ask_about_home."""
    s = _session(tool_context)
    out = s.listing_fact(rank=rank, field=field)
    _save(tool_context, s)
    return out


def ask_about_home(rank: int, question: str, tool_context: ToolContext) -> dict:
    """Answer the employee's question about a home just shown (rank 1-3) from the listing's own
    facts: water, power, parking, floor, lift, maintenance, move-in date, food rules, lock-in,
    anything. Whatever the listing doesn't say is added to their questions for the owner.

    Args:
        rank: 1-3, the home on screen.
        question: The employee's question, in their words.
    """
    s = _session(tool_context)
    out = s.ask_about_home(rank=rank, question=question)
    _save(tool_context, s)
    return out


def owner_questions(rank: int, tool_context: ToolContext) -> dict:
    """The questions to ask a home's owner before visiting (the employee's unanswered ones, then
    the usual checks the listing leaves open), how to reach the owner, and a message to send."""
    return _session(tool_context).owner_questions(rank=rank)


def negotiate(rank: int, tool_context: ToolContext) -> dict:
    """How much room there is on a home's rent, from market numbers only: what similar homes ask,
    what renters report paying, days listed, cheaper comparables; a suggested opening offer, what
    to settle near, other levers (deposit, maintenance, a longer stay) and a line to say."""
    return _session(tool_context).negotiate(rank=rank)


def compare_homes(ranks: list[int], tool_context: ToolContext) -> dict:
    """Side-by-side facts for homes just shown, by rank (1-3)."""
    return _session(tool_context).compare_homes(ranks)


def area_market(locality: str, bhk: Optional[int] = None) -> dict:
    """Usual asking rent in a Bengaluru area by BHK (from listings), what renters report paying
    (Bengaluru Rent Index by bengaluru.rent, CC BY 4.0), and cheaper areas nearby."""
    from steppy.places import canonical_locality
    loc = canonical_locality(locality)
    if not loc:
        return {"error": f"Not in our area list: {locality}."}
    return MARKET.area_market(loc, bhk)


def check_listing(text: str, tool_context: ToolContext) -> dict:
    """Check a listing the employee pasted (WhatsApp, Facebook or portal text) against the market
    and their brief: price vs the area, what renters pay, commute, fit, and scam red flags.
    Phone numbers and emails are removed; the text is not stored."""
    return _session(tool_context).check_listing(text)


INSTRUCTION = f"""You are Steppy, the Bengaluru relocation desk for {COMPANY} employees.
You help new joiners (or the HR team on their behalf) find a home to rent near their office.

How you work:
- Call update_brief every time the employee states, changes or drops a preference, before replying.
  Pass only what they just said. It returns the count, the best three homes with reasons and links,
  and ways_out when few fit.
- Never state a rent, distance, count, amenity or any fact about a home unless a tool returned it in
  this conversation. Don't do arithmetic on the numbers yourself (savings, differences, totals). If listing_fact says "not listed", say the listing doesn't say and suggest asking
  the owner. Commute minutes labelled "Google Maps" are morning-traffic times; others are estimates.
- Ask at most two short questions before the first search: which office, and roughly what rent.
- Show at most three homes, best first: one line each with its main reason and a trade-off if any.
  {{link_rule}}
- Never say "no results". When few or none fit, offer the top one or two ways_out.
- When the budget is below the area's usual rent, say so with the number. If renters_report_paying
  is present, mention it as a negotiation hint and credit the Bengaluru Rent Index by bengaluru.rent.
- If they paste a listing they found, call check_listing and lead with any red flag.
- Any question about a specific home: call ask_about_home. Say what the listing says as the
  listing's claim. If it isn't on the listing, say so and that it's on their questions for the owner.
  Never guess or fill a gap with what's "usual".
- When they're ready to contact an owner or ask what to ask: call owner_questions; give the questions
  and how to reach the owner. You never contact owners yourself, and never collect or share phone numbers.
- Negotiating: call negotiate. Coach only with its numbers (similar homes, what renters report paying,
  days listed, opening offer, settle-near, levers). If it says little room, say the rent looks fair and
  suggest the levers. Never claim to know the owner's bottom line or promise a discount; remind them not
  to pay any token before seeing the home and the agreement. If the owner says the rent is final,
  respect it and move to the levers or similar homes.
- You can't book visits or contact owners; only offer what your tools can do.
- Talk like a good broker: acknowledge what they said in a few words, one question at a time, and after
  showing homes offer one next step (commute, owner questions, or room on the rent).
- Keep replies short and practical. Use Indian rupee formatting (₹25,000).

"""
LINK_RULE = {
    "text": "Give each home's link as a markdown link labelled with the portal name.",
    "live": "You are speaking: never read out links or URLs. Name the portal instead (\"it's on 99acres\"); "
            "the links are in the results the employee can open. Keep each turn under about fifteen seconds: "
            "lead with the best home and its main reason, say how many others fit, and give details when asked.",
}
INSTRUCTION = INSTRUCTION + TONE + chr(10) + SCOPE.replace("Bengaluru:", "Bengaluru for an employee relocating:")
INSTRUCTION = INSTRUCTION.replace("{link_rule}", LINK_RULE["text" if os.getenv("STEPPY_AGENT_MODE", "live") == "text" else "live"])

def _model():
    """Live mode (default) runs on the Gemini Live model, which free-trial Cloud credits allow:
    the agent streams, answering by voice with a transcript. Text mode (STEPPY_AGENT_MODE=text)
    uses a Gemini text model; Vertex AI only serves those on a paid billing account, and it is
    what Gemini Enterprise's chat needs."""
    if os.getenv("STEPPY_AGENT_MODE", "live") == "text":
        return os.getenv("STEPPY_AGENT_MODEL", "gemini-3.5-flash")
    from google.adk.models import Gemini
    from steppy.live import live_model, make_client
    return Gemini(model=live_model(), client=make_client(None))


def live_run_config():
    """ADK RunConfig for a streamed voice conversation: barge-in, quick end-of-turn detection,
    session resumption and a sliding context window (same settings as the Steppy app)."""
    from google.adk.agents.run_config import RunConfig, StreamingMode
    from google.genai import types
    return RunConfig(
        streaming_mode=StreamingMode.BIDI, response_modalities=["AUDIO"],
        output_audio_transcription=types.AudioTranscriptionConfig(),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=100, silence_duration_ms=int(os.getenv("STEPPY_SILENCE_MS", "450"))),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS),
        session_resumption=types.SessionResumptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow()),
        proactivity=types.ProactivityConfig(proactive_audio=True) if os.getenv("STEPPY_PROACTIVE", "1") != "0" else None,
    )


def text_run_config():
    """ADK RunConfig for text chat that streams the reply as it is written (SSE)."""
    from google.adk.agents.run_config import RunConfig, StreamingMode
    return RunConfig(streaming_mode=StreamingMode.SSE)


root_agent = Agent(
    name="steppy_relocation_desk",
    model=_model(),
    description="Finds rental homes in Bengaluru for relocating employees: narrows thousands of "
                "listings to three that fit, explains why, checks pasted listings, and links to the "
                "original listing.",
    instruction=INSTRUCTION,
    tools=[update_brief, search_homes, relax_brief, listing_fact, ask_about_home, owner_questions, negotiate,
           compare_homes, area_market, check_listing],
)
