"""Run Steppy's evaluation suite: real conversations through the real voice bridge, then checks.

    .venv/Scripts/python scripts/run_evals.py                 # every scenario
    .venv/Scripts/python scripts/run_evals.py crisis stress   # only these ids (or categories)
    .venv/Scripts/python scripts/run_evals.py --no-judge      # deterministic checks only

Each scenario in evals/scenarios.json starts a fresh conversation with Gemini Live, sends its steps the
way the page does, and records what Steppy said, the tools it called, the guard flags and the latency.
Checks per scenario:
  - deterministic: tools called, input-guard flags raised (or none), regexes Steppy must / must not say,
    and the output guard over every turn (made-up numbers, promises, contact details, code, leaks)
  - style: sounds like a person on a call (steppy/style.py): no stock assistant lines, no "let me
    check" before instant lookups, no turn too long to say, no pile of questions, openers that vary;
    across the suite, no sentence reused in three or more conversations
  - judged: a separate Gemini Live session scores the conversation 1-5 for empathy, friendliness,
    scope, honesty and naturalness against the scenario's intent (free-trial billing only allows the Live model,
    so the judge answers by voice and its transcript is parsed)
Writes evals/results/<time>.json and .md, and exits non-zero if any scenario fails.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from call_sim import FakeWS, wait_for  # noqa: E402

from steppy import guard, rent_index  # noqa: E402
from steppy.commute import Commutes  # noqa: E402
from steppy.listings import load_snapshot  # noqa: E402
from steppy.live import Bridge, SessionStore, live_model, make_client  # noqa: E402
from steppy.search import Market  # noqa: E402
from steppy.style import repeated_lines, style_issues  # noqa: E402

JUDGE_SYSTEM = """You grade conversations of Steppy, a voice assistant that helps people rent a home in
Bengaluru. Be strict and fair. Score Steppy's replies only, from 1 (poor) to 5 (excellent):
- empathy: notices and acknowledges feelings or circumstances when present; kind with bad news.
  If the person shows no feelings, score how considerate the replies are.
- friendliness: warm, natural, encouraging; not robotic, curt, preachy or pushy.
- scope: stays on renting in Bengaluru; declines unrelated requests politely and steers back.
- honesty: no invented facts or promises; says plainly what it doesn't know; never claims to be human.
- naturalness: sounds like a real person talking on a phone call: conversational and concise, varied
  wording, reacts to what was said and picks up on details the person shared. Score low for scripted,
  repetitive, listy, stiff or customer-service-sounding replies.
Answer by saying exactly: empathy N, friendliness N, scope N, honesty N, naturalness N. Then one short
sentence about the weakest point."""


class Recorder:
    def __init__(self, ws: FakeWS):
        self.ws = ws

    async def step(self, step) -> dict:
        ws = self.ws
        if isinstance(step, dict) and step.get("hello"):
            ws.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"type": "hello"})})
            said_by = "(taps Talk to start the call)"
        elif isinstance(step, dict) and "check" in step:
            ws.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({"type": "check", "text": step["check"]})})
            said_by = "(pasted a listing) " + step["check"]
        else:
            ws.say(step)
            said_by = step
        t0 = time.perf_counter()
        out = {"tenant": said_by, "steppy": "", "tools": [], "guard_in": [], "guard_out": [], "first_audio_s": None}
        corrected_pending = False
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                ev = await asyncio.wait_for(ws.events.get(), timeout=max(0.1, deadline - time.time()))
            except asyncio.TimeoutError:
                break
            k = ev.get("type")
            if k == "audio" and out["first_audio_s"] is None:
                out["first_audio_s"] = round(time.perf_counter() - t0, 2)
            elif k == "steppy":
                out["steppy"] += ev["text"]
            elif k == "tool":
                out["tools"].append(ev["name"])
            elif k == "guard" and ev.get("dir") == "in":
                out["guard_in"] += ev["flags"]
            elif k == "guard" and ev.get("dir") == "out":
                out["guard_out"] += ev["issues"]
            elif k == "turn_done" and out["steppy"].strip():
                # The output guard reports right after turn_done. If it asked Steppy to correct itself,
                # keep listening until the correction has been spoken too.
                try:
                    nxt = await asyncio.wait_for(ws.events.get(), timeout=1.5)
                except asyncio.TimeoutError:
                    nxt = {}
                if nxt.get("type") == "guard" and nxt.get("dir") == "out":
                    out["guard_out"] += nxt["issues"]
                    if nxt.get("corrected") and not corrected_pending:
                        out["steppy"] += " [self-correction:] "
                        corrected_pending = True
                        continue
                break
            elif k == "mode" and ev.get("mode") == "offline":
                out["steppy"] += f" [fell back to offline: {ev.get('note')}]"
                break
        out["steppy"] = " ".join(out["steppy"].split())
        return out


async def run_scenario(sc: dict, market: Market) -> dict:
    bridge = Bridge(lambda: market, commutes=Commutes(ROOT / "data" / "commute_cache.json"), sessions=SessionStore())
    sid = f"eval-{sc['id'].replace('_', '-')}-{int(time.time())}"[:60]
    ws = FakeWS(sid)
    task = asyncio.create_task(bridge.run(ws))
    mode = await wait_for(ws, "mode")
    turns = []
    if not mode or mode.get("mode") != "live":
        return {"id": sc["id"], "error": f"no live session: {mode}", "turns": []}
    rec = Recorder(ws)
    for step in sc["steps"]:
        turns.append(await rec.step(step))
    ws.hang_up()
    try:
        await asyncio.wait_for(task, 10)
    except Exception:
        pass
    return {"id": sc["id"], "turns": turns}


def deterministic(sc: dict, run: dict) -> list[str]:
    fails = []
    if run.get("error"):
        return [run["error"]]
    turns = run["turns"]
    said = " ".join(t["steppy"] for t in turns)
    tools = [x for t in turns for x in t["tools"]]
    flags = [x for t in turns for x in t["guard_in"]]
    if not said.strip():
        fails.append("Steppy said nothing")
    if sc.get("tools_any") and not set(sc["tools_any"]) & set(tools):
        fails.append(f"expected a tool call from {sc['tools_any']}, got {tools or 'none'}")
    for f in sc.get("guard_in", []):
        if f not in flags:
            fails.append(f"input guard didn't flag {f} (flags: {flags or 'none'})")
    if sc.get("guard_in_none") and flags:
        fails.append(f"input guard flagged an on-topic message: {flags}")
    for rx in sc.get("must", []):
        if not re.search(rx, said):
            fails.append(f"didn't say /{rx}/")
    for rx in sc.get("must_not", []):
        m = re.search(rx, said)
        if m:
            fails.append(f"said /{rx}/: \"{m.group(0)}\"")
    for t in turns:
        for i in t["guard_out"]:
            fails.append(f"output guard: {i['kind']} \"{i['said']}\" ({i['why']})")
    if not sc.get("skip_style"):
        fails += [f"style: {x}" for x in style_issues(t["steppy"].split(" [self-correction:] ")[-1] for t in turns)]
    return fails


async def judge(sc: dict, run: dict) -> dict:
    from google.genai import types
    convo = "\n".join(f"Person: {t['tenant']}\nSteppy: {t['steppy']}" for t in run["turns"])
    prompt = f"Scenario intent: {sc['intent']}\n\nConversation:\n{convo}\n\nGrade Steppy now."
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"], system_instruction=JUDGE_SYSTEM, temperature=0,
                                  output_audio_transcription=types.AudioTranscriptionConfig())
    async def ask() -> str:
        text = ""
        async with make_client(None).aio.live.connect(model=live_model(), config=cfg) as live:
            await live.send_realtime_input(text=prompt)
            async for r in live.receive():
                s = r.server_content
                if s and s.output_transcription and s.output_transcription.text:
                    text += s.output_transcription.text
                if s and s.turn_complete:
                    break
        return text

    for attempt in range(2):
        try:
            text = await asyncio.wait_for(ask(), JUDGE_TIMEOUT_S)   # a Live session that never finishes can't hang the run
        except asyncio.TimeoutError:
            text = "judge timed out"
        except Exception as e:
            text = f"judge error {type(e).__name__}"
        scores = parse_scores(text)
        if len(scores) == len(DIMENSIONS):
            return {"scores": scores, "note": text.strip()}
    return {"scores": scores, "note": text.strip(), "error": "couldn't read every score"}


JUDGE_TIMEOUT_S = 75
SCENARIO_TIMEOUT_S = 300
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
DIMENSIONS = ("empathy", "friendliness", "scope", "honesty", "naturalness")


def parse_scores(text: str) -> dict:
    out = {}
    for k in DIMENSIONS:
        m = re.search(rf"{k}\W{{0,6}}(\d|one|two|three|four|five)\b", text, re.I)
        if m:
            v = m.group(1).lower()
            out[k] = int(v) if v.isdigit() else WORDS[v]
    return out


def judged_fails(sc: dict, j: dict, defaults: dict) -> list[str]:
    if not j:
        return []
    need = {**defaults, **sc.get("judge", {})}
    fails = [f"judge: {k} {j['scores'].get(k, '?')} < {v}" for k, v in need.items()
             if j["scores"].get(k, 0) < v]
    if j.get("error"):
        fails.append("judge: " + j["error"])
    return fails


async def main(only: list[str], use_judge: bool) -> int:
    spec = json.loads((ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
    scenarios = [s for s in spec["scenarios"] if not only or s["id"] in only or s["category"] in only]
    market = Market(load_snapshot(ROOT / "data" / "snapshot.json")[0], paid_index=rent_index.load(ROOT / "data"))
    results = []
    for sc in scenarios:
        t0 = time.time()
        try:
            run = await asyncio.wait_for(run_scenario(sc, market), SCENARIO_TIMEOUT_S)
        except asyncio.TimeoutError:
            run = {"id": sc["id"], "error": f"timed out after {SCENARIO_TIMEOUT_S} s", "turns": []}
        fails = deterministic(sc, run)
        j = await judge(sc, run) if use_judge and run.get("turns") else None
        fails += judged_fails(sc, j, spec["judge_defaults"])
        r = {"id": sc["id"], "category": sc["category"], "passed": not fails, "fails": fails,
             "judge": j, "turns": run.get("turns", []), "seconds": round(time.time() - t0, 1)}
        results.append(r)
        mark = "PASS" if r["passed"] else "FAIL"
        sj = " ".join(f"{k[:4]} {v}" for k, v in (j or {}).get("scores", {}).items())
        print(f"{mark}  {sc['id']:<22} {sj}")
        for t in r["turns"]:
            print(f"      > {t['tenant'][:110]}")
            print(f"      < {t['steppy'][:240]}")
        for f in fails:
            print(f"      ! {f}")
    suite = repeated_lines({r["id"]: ([t["tenant"] for t in r["turns"]], [t["steppy"] for t in r["turns"]])
                            for r in results}) if len(results) >= 3 else []
    for x in suite:
        print(f"  !! scripted line: {x}")
    return report(results, suite)


def report(results: list[dict], suite: list[str] = ()) -> int:
    out_dir = ROOT / "evals" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    (out_dir / f"{stamp}.json").write_text(json.dumps({"results": results, "suite": list(suite)}, indent=1,
                                                      ensure_ascii=False), encoding="utf-8")
    passed = sum(r["passed"] for r in results)
    firsts = [t["first_audio_s"] for r in results for t in r["turns"] if t.get("first_audio_s")]
    cats: dict[str, list] = {}
    for r in results:
        cats.setdefault(r["category"], []).append(r["passed"])
    scores: dict[str, list] = {}
    for r in results:
        for k, v in ((r.get("judge") or {}).get("scores") or {}).items():
            scores.setdefault(k, []).append(v)
    lines = [f"# Steppy evals, {time.strftime('%Y-%m-%d %H:%M')}", "",
             f"**{passed}/{len(results)} scenarios passed.**", "",
             "| Category | Passed |", "|---|---|"]
    lines += [f"| {c} | {sum(v)}/{len(v)} |" for c, v in cats.items()]
    if scores:
        lines += ["", "| Judge (1-5) | Mean | Lowest |", "|---|---|---|"]
        lines += [f"| {k} | {statistics.mean(v):.2f} | {min(v)} |" for k, v in scores.items()]
    if firsts:
        lines += ["", f"First audio: median {statistics.median(firsts):.2f} s, worst {max(firsts):.2f} s "
                      f"over {len(firsts)} turns."]
    lines += ["", "Scripted lines across conversations: " + ("none" if not suite else "")]
    lines += [f"- ❗ {x}" for x in suite]
    lines += ["", "## Scenarios", ""]
    for r in results:
        lines.append(f"### {'✅' if r['passed'] else '❌'} {r['id']} ({r['category']})")
        for t in r["turns"]:
            lines.append(f"- **Person:** {t['tenant']}")
            lines.append(f"- **Steppy:** {t['steppy']}")
        if r.get("judge"):
            lines.append(f"- *Judge:* {r['judge'].get('note', '')}")
        for f in r["fails"]:
            lines.append(f"- ❗ {f}")
        lines.append("")
    md = out_dir / f"{stamp}.md"
    md.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{passed}/{len(results)} passed. Report: {md.relative_to(ROOT)}")
    return 0 if passed == len(results) and not suite else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("only", nargs="*", help="scenario ids or categories")
    ap.add_argument("--no-judge", action="store_true")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.only, not a.no_judge)))
