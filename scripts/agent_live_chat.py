"""Talk to the relocation-desk ADK agent in Live (streaming) mode, on free Cloud credits.

    .venv/Scripts/python scripts/agent_live_chat.py

Sends typed lines through ADK's LiveRequestQueue; the agent answers by voice (Gemini Live), and
this prints the transcript and every tool call. Same agent, tools and rules as text mode.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from google.adk.agents.live_request_queue import LiveRequestQueue  # noqa: E402
from google.adk.agents.run_config import RunConfig, StreamingMode  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from steppy_agent.agent import live_run_config, root_agent  # noqa: E402

DEMO = [
    "Hi, I'm joining the Embassy Tech Village office next month. I need a 2BHK, up to 40k, within 30 minutes.",
    "I have a dog, by the way.",
    "Is the first one furnished? And is there power backup?",
    "Is the rent fair? Can I bargain?",
    "Someone sent me this, is it legit? 'URGENT 2bhk Koramangala only 12000/- rent. Owner abroad, pay 10k token "
    "advance on GPay to block, keys couriered.'",
]


async def main(lines: list[str]) -> None:
    runner = InMemoryRunner(agent=root_agent, app_name="steppy")
    session = await runner.session_service.create_session(app_name="steppy", user_id="employee")
    queue = LiveRequestQueue()
    cfg = live_run_config()
    turn_done = asyncio.Event()
    said: list[str] = []
    audio = {"bytes": 0}

    async def consume():
        async for ev in runner.run_live(user_id="employee", session_id=session.id,
                                        live_request_queue=queue, run_config=cfg):
            for p in (ev.content.parts if ev.content else []) or []:
                if p.function_call:
                    print(f"  tool {p.function_call.name}({dict(p.function_call.args or {})})")
                elif p.function_response:
                    r = p.function_response.response or {}
                    if "count" in r:
                        print(f"   -> count={r.get('count')} top={[t['home'] for t in r.get('top', [])]}")
                    elif "flags" in r:
                        print(f"   -> flags={len(r.get('flags', []))} watch={len(r.get('watch', []))}")
                    elif "value" in r:
                        print(f"   -> {r.get('field')}: {r.get('value')}")
                elif p.inline_data and p.inline_data.data:
                    audio["bytes"] += len(p.inline_data.data)
            if ev.output_transcription and ev.output_transcription.text and not ev.partial:
                said.append(ev.output_transcription.text)
            if ev.turn_complete and (said or audio["bytes"]):
                turn_done.set()

    task = asyncio.create_task(consume())
    try:
        for line in lines:
            print(f"\nEMPLOYEE: {line}")
            said.clear(); audio["bytes"] = 0; turn_done.clear()
            t0 = time.time()
            queue.send_content(types.Content(role="user", parts=[types.Part(text=line)]))
            try:
                await asyncio.wait_for(turn_done.wait(), timeout=60)
            except asyncio.TimeoutError:
                print("  (no reply within 60 s)")
            print(f"STEPPY ({time.time() - t0:.1f}s, {audio['bytes'] / 48000:.1f}s of speech): {' '.join(said).strip()}")
    finally:
        queue.close()
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or DEMO))
