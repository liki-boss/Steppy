"""Smoke-test the Gemini Live setup without a browser: one typed turn, real tool calls.

    .venv/Scripts/python scripts/live_smoke.py "I work at Embassy Tech Village, need a 1BHK under 25k"

Prints the tools Gemini called, what Steppy said (output transcription), how much audio
came back, and the time to first audio. Uses the same config as the app.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import os  # noqa: E402

from google import genai  # noqa: E402
from google.genai import types  # noqa: E402

from steppy.live import MODEL, SYSTEM, TOOLS, VOCAB, VOICE, live_model, make_client, run_tool  # noqa: E402
from steppy.listings import load_snapshot  # noqa: E402
from steppy.sample_data import generate  # noqa: E402
from steppy.search import Market  # noqa: E402
from steppy.session import Session  # noqa: E402


async def main(lines: list[str]) -> None:
    snap = ROOT / "data" / "snapshot.json"
    market = Market(load_snapshot(snap)[0] if snap.exists() else generate())
    session = Session(market)
    client = make_client(os.getenv("GEMINI_API_KEY"))
    config = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction=SYSTEM,
        input_audio_transcription=types.AudioTranscriptionConfig(custom_vocabulary=VOCAB),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        tools=[types.Tool(function_declarations=[types.FunctionDeclaration(**t) for t in TOOLS])],
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE))),
    )
    print(f"model: {MODEL}  listings: {len(market.listings)}")
    t0 = time.time()
    async with client.aio.live.connect(model=live_model(), config=config) as live:
        print(f"connected in {time.time() - t0:.2f}s")
        for line in lines:
            print(f"\nTENANT: {line}")
            session.hear(line)
            sent = time.time()
            await live.send_realtime_input(text=line)
            said, audio, first_audio, tool_called = [], 0, None, False
            deadline = time.time() + 45
            while time.time() < deadline:
                done = False
                async for resp in live.receive():
                    sc = resp.server_content
                    if sc:
                        if sc.output_transcription and sc.output_transcription.text:
                            said.append(sc.output_transcription.text)
                        if sc.model_turn:
                            for p in sc.model_turn.parts or []:
                                if p.inline_data and p.inline_data.data:
                                    audio += len(p.inline_data.data)
                                    first_audio = first_audio or time.time() - sent
                        if sc.turn_complete and (audio > 0 or not tool_called):
                            done = True  # a turn that only carried a tool call is followed by the spoken one
                    if resp.tool_call:
                        tool_called = True
                        outs = []
                        for fc in resp.tool_call.function_calls or []:
                            args = dict(fc.args or {})
                            result = run_tool(session, fc.name, args)
                            print(f"  tool {fc.name}({args}) -> count={result.get('count')} "
                                  f"top={[t['home'] for t in result.get('top', [])]}"
                                  f"{' ways_out=' + str([w['say'] for w in result['ways_out']]) if result.get('ways_out') else ''}")
                            outs.append(types.FunctionResponse(id=fc.id, name=fc.name, response={"result": result}))
                        await live.send_tool_response(function_responses=outs)
                if done:
                    break
            session.end_turn()
            secs = audio / 2 / 24000
            print(f"STEPPY: {''.join(said).strip()}")
            print(f"  audio {secs:.1f}s, first audio after {first_audio or 0:.2f}s; brief chips: {session.describe_brief()}")


if __name__ == "__main__":
    lines = sys.argv[1:] or [
        "Hi, I just joined a company at Embassy Tech Village and I need a place to rent.",
        "One bedroom, under twenty-five thousand. And I have a dog.",
        "Is the first one furnished?",
    ]
    asyncio.run(main(lines))
