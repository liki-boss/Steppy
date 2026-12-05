# Steppy: a Bengaluru rental broker you talk to

Steppy is a voice agent that helps people find a home to rent in Bengaluru. You talk to it the way you would
to a good local broker: say where you work, roughly what rent and how many bedrooms you need, and it asks
follow-up questions, shortlists three homes with reasons, tells you when your budget is below what the area
usually costs, coaches you on negotiating, and gives you the questions to ask the owner before you visit.

It is built on the **Gemini Live API**: Gemini does the talking, and plain code decides the facts. Every rent,
commute time and amenity Steppy mentions comes from a tool call on real listing data. Anything a listing
doesn't say goes on your list of questions for the owner, never guessed.

Built for the YourStory *Build with Google Gemini* hackathon.

## What's inside

- **Voice that streams both ways:** about 1 s to the first word, barge-in, and session resumption, so a dropped connection carries on the same conversation.
- **Grounded answers:** a search that explains its ranking, area medians, the Bengaluru Rent Index (bengaluru.rent), Google Maps commute times, and a deal checker that flags scam patterns in pasted listings.
- **Guardrails:** stays on renting, resists prompt injection, removes phone numbers and IDs, won't filter by religion or caste, responds with care to distress (Tele-MANAS, 14416), and checks every spoken number against tool results.
- **Evals:** 24 scripted conversations through the real voice bridge. They use fixed checks plus a Gemini judge scoring empathy, friendliness, scope, honesty and naturalness. The latest run passed 23 of 24.

## Run it

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt   # macOS/Linux: .venv/bin/pip
cp .env.example .env                            # add a Gemini API key, or Vertex AI settings
```

| What | Command |
|---|---|
| Streamlit app (type or record, spoken replies) | `streamlit run streamlit_app.py` |
| Web app (real-time voice call) | `uvicorn steppy.server:app --port 8080` |
| Tests (no model needed) | `pytest -q` |
| Evals (uses Gemini Live) | `python scripts/run_evals.py` |

Without Gemini credentials both apps run in typed mode, with replies built from the same search. The real
listings snapshot is not in this repository. Without it, Steppy serves generated sample homes, which are
clearly labelled. `scripts/fetch_listings.py` builds a real snapshot from your own data-provider account.

## Layout

| Path | What it is |
|---|---|
| `steppy/` | The search, tools, guardrails (`guard.py`), voice bridge (`live.py`), and grounding and style checks |
| `streamlit_app.py` | The Streamlit app, which plays one turn at a time through the same voice bridge (`steppy/turn.py`) |
| `web/` | The real-time web page |
| `steppy_agent/` | The same broker as an ADK agent for Gemini Enterprise (`requirements-agent.txt`) |
| `evals/`, `scripts/run_evals.py` | Conversation scenarios and the eval runner; reports are in `evals/results/` |
| `docs/GUIDE.md` | The detailed guide: data sources, latency measurements, guardrails, eval history |
