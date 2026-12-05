"""Talk to the Steppy relocation-desk ADK agent from the terminal, with tool calls shown.

    .venv/Scripts/python scripts/agent_chat.py                 # scripted demo conversation
    .venv/Scripts/python scripts/agent_chat.py "your message"  # one turn
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from steppy_agent.agent import root_agent, text_run_config  # noqa: E402

DEMO = [
    "Hi, I'm joining the Embassy Tech Village office next month. I need a 2BHK, up to 40k, within 30 minutes.",
    "I have a dog, by the way.",
    "Is the first one furnished?",
    "Someone sent me this, is it legit? 'URGENT 2bhk Koramangala only 12000/- rent. Owner abroad, pay 10k token advance on GPay to block, keys couriered. whatsapp 9845054321'",
]


async def main(lines: list[str]) -> None:
    runner = InMemoryRunner(agent=root_agent, app_name="steppy")
    session = await runner.session_service.create_session(app_name="steppy", user_id="employee")
    for line in lines:
        print(f"\nEMPLOYEE: {line}")
        t0 = time.time()
        reply = []
        first = None
        async for ev in runner.run_async(user_id="employee", session_id=session.id, run_config=text_run_config(),
                                         new_message=types.Content(role="user", parts=[types.Part(text=line)])):
            if ev.partial:  # streamed tokens: print as they arrive; the final event repeats the full text
                for p in (ev.content.parts if ev.content else []) or []:
                    if p.text:
                        first = first or time.time() - t0
                        print(p.text, end="", flush=True)
                continue
            for p in (ev.content.parts if ev.content else []) or []:
                if p.function_call:
                    print(f"  tool {p.function_call.name}({dict(p.function_call.args or {})})")
                elif p.function_response:
                    r = p.function_response.response or {}
                    if "count" in r:
                        print(f"   -> count={r.get('count')} top={[t['home'] for t in r.get('top', [])]}")
                elif p.text and ev.author == root_agent.name:
                    reply.append(p.text)
        print(f"\nSTEPPY (first words {first or 0:.1f}s, done {time.time() - t0:.1f}s): {''.join(reply).strip()}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or DEMO))
