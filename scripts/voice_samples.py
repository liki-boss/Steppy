"""Save the same Steppy line in several Gemini Live voices, to pick one by ear.

    .venv/Scripts/python scripts/voice_samples.py                 # default voices
    .venv/Scripts/python scripts/voice_samples.py Kore Leda       # just these

Writes data/voice_samples/<voice>.wav (24 kHz mono). Set the one you like as STEPPY_VOICE in .env.
"""
from __future__ import annotations

import asyncio
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from steppy.live import live_model, make_client  # noqa: E402

VOICES = ["Kore", "Sulafat", "Achird", "Aoede", "Leda"]
LINE = ("Hi, Steppy here, your AI broker for Bengaluru rentals. Oh, Manyata, nice. There's a one BHK in "
        "Thanisandra for about twenty-three thousand, roughly fifteen minutes by bike. Want me to check "
        "what the owner says about water?")


async def sample(voice: str, out: Path) -> float:
    from google.genai import types
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        system_instruction="Read the user's text aloud exactly as written, warmly and naturally, like a friendly "
                           "Bengaluru broker on a phone call. Say nothing else.",
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
            prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))))
    pcm = bytearray()
    async with make_client(None).aio.live.connect(model=live_model(), config=cfg) as live:
        await live.send_realtime_input(text=LINE)
        async for r in live.receive():
            sc = r.server_content
            if sc and sc.model_turn:
                for p in sc.model_turn.parts or []:
                    if p.inline_data and p.inline_data.data:
                        pcm += p.inline_data.data
            if sc and sc.turn_complete:
                break
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(bytes(pcm))
    return len(pcm) / 48000


async def main(voices: list[str]) -> None:
    out_dir = ROOT / "data" / "voice_samples"
    out_dir.mkdir(parents=True, exist_ok=True)
    for v in voices:
        try:
            secs = await sample(v, out_dir / f"{v}.wav")
            print(f"{v:<10} {secs:4.1f} s  -> {(out_dir / f'{v}.wav').relative_to(ROOT)}")
        except Exception as e:
            print(f"{v:<10} failed: {type(e).__name__}: {str(e)[:120]}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or VOICES))
