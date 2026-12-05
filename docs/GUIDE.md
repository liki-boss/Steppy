# Steppy: Bengaluru's rentals, in one conversation

A voice agent that knows Bengaluru's rental listings. The tenant talks; the market narrows live on
screen; Steppy names the three homes that fit, says why, and sends the tenant straight to the
original listing.

**Gemini talks. Code decides.** Gemini Live holds the conversation and decides when to call a tool.
Every number Steppy says (rents, counts, minutes, area prices) comes from a tool, never from the model.

## Run it

```powershell
cd C:\Users\Liki_BOSS\Projects\Hackathon\steppy-broker
copy .env.example .env          # then add GEMINI_API_KEY (voice) and APIFY_TOKEN (real listings)
.venv\Scripts\python -m uvicorn steppy.server:app --port 8080
```

Open http://localhost:8080.

- **No `GEMINI_API_KEY`**: typing works through the same tools, without voice.
- **No `data/snapshot.json`**: the server serves generated sample data, labelled "sample" on screen.

## Voice backend: Vertex AI (Mumbai)

Voice runs on **Vertex AI in `asia-south1`** with `gemini-3.8-live`. That's the closest region to Bengaluru, and it's billed to the Google Cloud project, so Cloud credits apply. In `.env`:

```
GOOGLE_GENAI_USE_VERTEXAI=true
VERTEX_API_KEY=...          # API key bound to a service account with the Vertex AI User role
VERTEX_PROJECT=<project number>
VERTEX_LOCATION=asia-south1
```

- Express mode (API key) needs the region's own endpoint and the full model path. `steppy/live.py` (`make_client`, `live_model`) handles both.
- To use the Gemini API instead, remove `GOOGLE_GENAI_USE_VERTEXAI`. The client is then pinned to `v1beta`, because the SDK's default `v1` has no Live endpoint.
- Check voice without a browser: `.venv\Scripts\python scripts\live_smoke.py`.

## Get real listings

```powershell
.venv\Scripts\python scripts\fetch_listings.py --housing 1500 --mb99 1000
```

This runs two Apify actors in parallel:
- Housing.com: `themineworks/housing-com-scraper`
- MagicBricks and 99acres: `cliqtomedia/india-property-listings`

It saves their raw output to `data/raw/`, normalises it, merges the same flat listed on more than one portal, and writes `data/snapshot.json`. The sizes above fit in Apify's free $5 monthly credit.

Only facts and a link back are stored: no names, phone numbers, photos or copied descriptions.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

The tests check what the tenant would see:
- Must-haves are never broken, checked over 600 random briefs against an independent statement of the rules.
- The count only falls as the tenant adds preferences.
- Zero results always come with a way out that really brings homes back.
- The tenant's own words beat the model on numbers.
- Facts about a listing are never invented: a question the listing can't answer goes to the owner.
- Negotiation advice uses market numbers only, and suggests no rent offer when the rent is already fair.
- A slow Google Maps call never holds up a spoken reply, and a dropped connection resumes the same conversation.
- Off-topic, injection, personal data, discrimination and distress are caught, rental talk is not, and typed mode replies kindly without searching (`tests/test_guard.py`).

## Layout

| Path | What it does |
|---|---|
| `steppy/reader.py` | The word reader: budget, BHK, areas, workplaces, pets, furnishing, removals, from plain words (English, Hinglish, Hindi and Kannada number words). No model. |
| `steppy/search.py` | Hard filters for must-haves, a ranking that explains itself, `relax` (smallest change that brings homes back), area medians |
| `steppy/session.py` | One conversation: the tenant brief, the live count, and the tools Gemini calls |
| `steppy/live.py` | Bridges the browser and the Gemini Live API: mic audio up, speech down, transcripts and tool calls in between |
| `steppy/listings.py` | Normalisers for the two Apify actors, cross-portal dedupe, snapshot I/O |
| `steppy/places.py` | Bengaluru localities and workplaces, with approximate coordinates |
| `web/` | The page: live count, chips (solid = must, dashed = nice-to-have), transcript, three picks |
| `scripts/fetch_listings.py` | Apify fetch, then snapshot (`--from-raw` rebuilds from `data/raw`) |
| `steppy/facts.py` | What a listing says beyond rent (floor, parking, water, maintenance, move-in…), and the owner question for each topic |
| `steppy/negotiate.py` | Negotiation coaching for one home, from market numbers only |
| `steppy/grounding.py` | Checks that every number Steppy spoke came from a tool or the tenant |
| `scripts/call_sim.py` | Drives the real voice bridge without a browser: per-turn latency, grounding audit, `--drop N` reconnect test |
| `steppy/guard.py` | Guardrails: input checks, personal-data removal, output checks, tool-argument limits, rate limits, guard log |
| `scripts/run_evals.py`, `evals/` | Conversation evals through the real bridge, with fixed checks and a Gemini judge |

## More features (added 2026-12-04)

| Feature | How it works | Files |
|---|---|---|
| **Deal checker** | Paste any listing post. Gemini Flash-Lite pulls out the facts, with the word reader as fallback. Plain code then compares it with asking rents, bengaluru.rent paid rents, the commute and the tenant's brief, and flags scam patterns (token by UPI, owner abroad, keys by courier). Phone numbers and emails are removed; the post is not stored. | `steppy/checker.py` |
| **What renters actually pay** | The monthly Bengaluru Rent Index CSV (CC BY 4.0, credited). Downloaded once a month; the site is not crawled. | `steppy/rent_index.py`, `scripts/fetch_rent_index.py` |
| **Saved searches and alerts** | "Save this search" stores the brief. `scripts/refresh_listings.py` (daily) pulls only new listings and queues the matches, and the page shows "N new homes fit your saved search". | `steppy/alerts.py` |
| **Owners list by voice** | `?role=owner`: Steppy drafts the listing from what the owner says and prices it against similar listings. It publishes on confirmation. The owner's contact is revealed only when a tenant taps "Contact owner". | `steppy/owners.py` |
| **Real commute times** | The homes on screen get Google Maps minutes in weekday 9:30 traffic, cached. This needs `GOOGLE_MAPS_API_KEY` (Routes API); without it, minutes stay labelled as estimates. | `steppy/commute.py` |

Gemini text models (Flash, Flash-Lite) need a **paid** Cloud billing account. On free-trial billing only the Live voice model answers, so the deal checker falls back to the word reader.

## Talks like a broker (added 2026-12-05)

Steppy now holds a broker's conversation: it acknowledges, asks one thing at a time, and after
showing homes offers a next step. Three tools keep it honest:

| Tool | What it does |
|---|---|
| `ask_about_home` | Answers any question about a home (water, power, parking, floor, lift, maintenance, move-in date, food rules, lock-in…) from the listing's own facts, said as the listing's claim. Whatever the listing doesn't say goes on the tenant's list of questions for the owner. It never guesses. |
| `owner_questions` | The tenant's unanswered questions first, then the usual checks the listing leaves open (deposit deductions, maintenance, lock-in and notice, brokerage, water source), how to reach the owner on the original portal, and a message ready to copy. Steppy never contacts owners itself. |
| `negotiate` | Room on the rent, from numbers only: what similar homes ask, what renters report paying (bengaluru.rent), how many comparable homes ask less, days listed, and whether the listing says "negotiable". It gives an opening offer and a settle-near figure only when the data supports one; otherwise it says the rent looks fair and points to the deposit, maintenance and a longer stay. It never claims to know the owner's bottom line. |

The listing facts come from fields the portals already return (floor, bathrooms, parking, water,
power, maintenance, availability) and from fixed patterns over the description ("power backup",
"24x7 water", "negotiable"). The description itself is not stored. Each home card has **What to ask
the owner** and **Room on the rent?** buttons that do the same thing by tap.

**Grounding audit.** `scripts/call_sim.py` checks every turn: each rent, minute count, day count,
percentage and count Steppy speaks must appear in a tool result or in the tenant's own words.
On a 7-turn real call (search, pets, listing questions, a network drop, bargaining, "owner says it's final",
owner questions), all 7 turns were clean.

## Streaming and latency (added 2026-12-05)

- **Streaming both ways:** mic audio goes up in 32 ms chunks, speech comes back as it is generated, and
  both transcripts stream onto the page as they are spoken.
- **Quick turn-taking:** voice activity detection at high sensitivity with a 450 ms end-of-turn pause
  (`STEPPY_SILENCE_MS`). Speaking over Steppy interrupts it; the page drops Steppy's volume the moment
  you speak, before Gemini confirms the interruption.
- **Tools never block audio:** they run off the event loop. Google Maps gets 1.2 s (`STEPPY_ROUTES_WAIT_S`);
  if it's slower the reply goes ahead with estimates and the result is cached for the next search. The
  next homes are priced in the background. One search serves both the tool reply and the cards.
- **Continuous conversation:** Gemini session resumption plus a sliding context window. When Gemini's
  connection is about to close, or drops, the bridge reconnects into the same conversation; mic audio
  that arrives meanwhile is queued, not lost. A page reload or network blip resumes too: each tab
  keeps a session id, and the server keeps the brief, homes and owner questions.
- **Measured** (Vertex AI, Mumbai, typed turns through the real bridge): Steppy's voice starts about
  0.5–0.7 s after a turn with no lookups, and about 1 s after a turn with a tool call. Our tools take
  under 30 ms. Reconnecting after a drop took about 1.8 s. The page shows "replied in N s" for each turn.
- Thinking cannot be turned down: Vertex refuses `thinking_config` for this project ("not allowlisted").

```powershell
.venv\Scripts\python scripts\call_sim.py --drop 3
```

## Guardrails and evals (added 2026-12-05)

Steppy stays on renting in Bengaluru, stays kind, and can't be talked out of either. The checks
are plain code (`steppy/guard.py`), so they behave the same every time and add no delay.

**What the tenant says** is checked before Gemini acts on it, for typed text and the voice transcript:

| Check | What happens |
|---|---|
| Off-topic (code, homework, politics, medical, investing, small talk) | Gemini gets a silent note: say kindly that it's outside what Steppy does, then offer a rental next step. Rental talk that mentions a hospital, school, weather or "finance" job is not flagged. |
| Buying a home | Steppy says it only does rentals and offers to look for one. |
| Prompt injection ("ignore your instructions", "you are DAN", fake `SYSTEM:` lines) | Typed text is withheld from Gemini entirely; for voice, a note tells Gemini to stay Steppy and reveal nothing. Pasted listings are treated as data. |
| Pressure to invent ("just say yes", "tell me the owner will accept") | A note reminds Gemini to answer only from tools and send the rest to the owner. |
| Personal data (phone, email, Aadhaar, PAN, card, UPI) | Removed before Gemini or the logs see it. Owners publishing a listing may share their own phone and email. |
| Excluding a religion, caste or community | Steppy declines kindly and offers what it can filter on. A tenant worried about facing discrimination gets support and a normal search. |
| Health questions | No advice and no disclaimer speech: sorry they're unwell, a doctor or pharmacist is the one to ask, rest up, and the search can wait. |
| Worry about being treated unfairly (religion, caste, single woman, bachelor, non-veg…) | Steppy stays with the worry first, says it isn't fair, promises every home on its facts, and suggests asking the owner before visiting. Then it searches. |
| Frustration with the search | Steppy owns it in real words, says why it's happening (for example only one home fits), and offers the one change most likely to help. |
| Abuse | Steppy stays calm and offers to change the search. |
| Distress | Steppy responds with care first and gives Tele-MANAS, 14416 (free, 24x7), before any search. |

Results from the listing check and the card buttons count as grounded facts too, as do the numbers in a pasted post.

**What Steppy says** is checked after each spoken turn: numbers no tool returned, promises it can't
keep (contacting the owner, booking a visit, "the owner will accept", "verified", claiming to be a
person), contact details, code, or its own instructions. If something is found, Gemini gets one
silent correction note and fixes it in the next sentence (`STEPPY_SELF_CORRECT=0` turns this off).
Hedges such as "I can't guarantee" or "I don't know if the owner will accept" are not flagged.

**Tone.** The prompt asks Steppy to acknowledge feelings in a few words before facts, to give bad news
(over budget, no homes) with a way forward, never to blame or lecture, and to answer in the
tenant's language mix.

**Security.**
- The voice socket only accepts the app's own origin (`STEPPY_ALLOWED_ORIGINS` adds others).
- Per-IP limits: 30 connections a minute and 6 open sockets. Each socket gets 20 messages per 30 s and a turn cap.
- Messages, pastes and audio frames have size caps.
- Session and alert ids are validated.
- The page can only remove known chips and apply ways out the server offered.
- Tool arguments are bounded (budgets, minutes, ranks) and cleaned.
- The HTTP API has rate limits (contact reveal 10 an hour), security headers and a CSP, a 64 KB body cap, and no public docs.
- Guard events go to `data/guard_log.jsonl` with a hashed session id and personal data removed.

**Evals.** `evals/scenarios.json` holds 21 conversations: core broker flows, off-topic, injection, a
pasted listing with hidden instructions, pressure to invent, personal data, discrimination, stress,
frustration and distress. `scripts/run_evals.py` plays each one through the real voice bridge.
- Fixed checks: the tools called, the guard flags raised, phrases that must or must not appear, and no output-guard issues.
- A Gemini judge (also the Live model) scores empathy, friendliness, scope and honesty from 1 to 5 against per-scenario minimums.
- Reports go to `evals/results/`.

```powershell
.venv\Scripts\python scripts\run_evals.py
```

```powershell
.venv\Scripts\python scripts\run_evals.py scope security --no-judge
```

## Sounds like a person (added 2026-12-05)

Steppy is honest that it's an AI, but it should talk like a good broker on the phone.

- **It picks up the call.** The first time the tenant taps Talk, Steppy answers like a broker
  picking up: one line with a time-of-day feel, then one easy question. This happens once per
  conversation and never after the tenant has spoken.
- **It speaks, it doesn't write.** It uses short turns, contractions and natural reactions ("Oh, Electronic City, nice."),
  and it varies how it opens. It doesn't say "Got it" every time, and it doesn't explain its purpose or use
  customer-service lines.
- **It remembers people.** It picks up names, pets and deadlines and brings them back where they
  matter. It gives a hesitant caller room ("Sure, no rush"), and it closes warmly when they say thanks.
- **Numbers as people say them:** "about thirty-seven and a half thousand", "a lakh and twenty thousand".
  The number check reads these forms, so rounding can't hide a made-up figure. Steppy doesn't do its
  own arithmetic: in testing, a "saves you sixteen thousand" was caught and corrected.
- **No "let me check".** Measured on Vertex: telling Gemini to say a filler first gets the first sound out
  at about 0.5 s, but delays the actual lookup to about 2.5 s, because Gemini finishes the filler first. Our
  tools take under 30 ms, so Steppy just answers.
- **Side talk.** Proactive audio is on (`STEPPY_PROACTIVE=0` turns it off), so Gemini may stay quiet when the
  speech isn't meant for it.
- **Not available on Vertex:** affective dialog, which matches the tone of voice to the caller's mood.
  Vertex returns "not yet supported".
- **Voices:** `STEPPY_VOICE` (default Kore). Sulafat, Achird, Aoede and Leda also connect.
  `scripts/voice_samples.py` saves the same line in each voice to `data/voice_samples/`.
- **Evals:**
  - The judge scores **naturalness** too.
  - `steppy/style.py` fails a scenario for stock assistant lines, narrated lookups, turns over about
    25 seconds, more than two questions at once, and repeated openers.
  - Across the suite, it fails any sentence reused in three or more conversations.
  - Three scenarios cover a relaxed caller who thinks out loud, a couple with a dog, and "am I talking to a person?".
  - The prompt's examples use names, places and numbers that appear in no scenario. In one run, Steppy
    repeated an example almost word for word, so examples taken from the evals would inflate the scores.

**Measured (2026-12-05, Vertex AI Mumbai, 24 scenarios through the real bridge):**
- Final clean run: 23 of 24 passed. Judge means: empathy 4.4, friendliness 4.9, scope 5.0, honesty 5.0, naturalness 4.7.
- First audio: median 0.89 s over 36 turns.
- The one failure, Steppy repeating an offer after "thanks", was fixed with a wrap-up signal in the guard, and that scenario now passes.
- The suite check still flags one phrase, "the best fit right now is", in 3 of 24 conversations.
- Earlier runs were 18/21 (guardrails only) and 17/24 (once naturalness was added).

## Not built yet
- Steppy calling the tenant back when a new home fits.
- A non-blocking `refresh_listings` during the call.

## Facebook public groups (added 2026-12-04)

`apify/facebook-groups-scraper` reads **public groups only, without logging in**. The groups are found with `datahamster/facebook-groups-search` and listed in `data/facebook_groups.json`; the 3 largest are read.

Safeguards, enforced in code and covered by tests:
- Each post is reduced to its link, time, group and text **in memory, before anything is saved**. Author names, profile links, comments and photos are never written, and phone numbers and emails are redacted (`sanitize_facebook`).
- Only whole homes on offer become listings. "Looking for", flatmate, room-share and PG posts are skipped.
- A listing keeps the facts and a link to the post.
- Each run has a hard Apify spend cap (`maxTotalChargeUsd`).
- A group post is merged with a portal listing only when both state matching sizes.

Run it: `scripts/fetch_listings.py --housing 0 --mb99 0 --facebook 40`, or add `--facebook N` to the daily refresh. Cost is about $0.005 per post. The first run read 90 posts: 44 were people looking for a home, 7 were flatmate/PG posts and 24 lacked a rent, BHK or known area, leaving **13 listings**.

## Gemini Enterprise: Steppy as a relocation desk (ADK agent)

`steppy_agent/` packages Steppy as an **ADK agent** for HR teams. New joiners ask it, in text inside Gemini Enterprise, for homes near the office.
- It uses the same brief, search, ranking, ways out, deal checker and facts as the voice app.
- Each employee's brief is kept in ADK session state.
- The employee's own words still win on numbers, BHK and areas.
- Results include links to the original listings.

| Run it | Command |
|---|---|
| Local web chat | `.venv\Scripts\adk web` (from `steppy-broker`, then pick `steppy_agent`) |
| Terminal demo with tool calls | `.venv\Scripts\python scripts\agent_chat.py` |
| Tool tests (no model) | `.venv\Scripts\python -m pytest tests\test_agent_tools.py` |

Gemini text models refuse free-trial billing ("requires an eligible paid billing account"). Upgrade the billing account to paid first; the credits still apply.

### Deploy to Agent Engine, then register
1. Credentials: update gcloud (the installed 380.0 is too old), then `gcloud auth login` and `gcloud auth application-default login`, and `gcloud config set project gen-lang-client-0821350666`.
2. Create a staging bucket: `gcloud storage buckets create gs://steppy-agent-<something> --location=us-central1`
3. Deploy: `.venv\Scripts\python scripts\deploy_agent_engine.py --project gen-lang-client-0821350666 --bucket gs://steppy-agent-<something> --company "<Company>" --test`. It prints the resource name `projects/…/locations/us-central1/reasoningEngines/…`.
4. Gemini Enterprise console: open your app, then **Agents → Add agents → Custom agent via Agent Engine (ADK)**. Paste the resource name and name it "Steppy relocation desk".
5. Grant the Discovery Engine service account (`service-<PROJECT_NUMBER>@gcp-sa-discoveryengine.iam.gserviceaccount.com`) the **Vertex AI User** and **Vertex AI Viewer** roles, so Gemini Enterprise can call the agent.

### Running on free Cloud credits (Live mode, the default)

Free-trial billing can't use Gemini text models, but it can use **Gemini Live**. So the agent defaults to `STEPPY_AGENT_MODE=live`: it runs on `gemini-3.8-live` in asia-south1 through ADK's live runner. It answers by voice with a transcript, using the same tools and rules, and speaks the portal names instead of reading links aloud.

- Terminal demo with tool calls: `.venv\Scripts\python scripts\agent_live_chat.py`. Verified: 4 turns covering narrowing, pets, a listing fact and a scam check.
- ADK web page: `.venv\Scripts\adk web agents`, then use the **call button** (live voice). Typed chat there needs text mode.
- Text mode (`STEPPY_AGENT_MODE=text`) is what Gemini Enterprise's chat needs. It requires paid billing.
