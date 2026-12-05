"""Entry for `adk web agents/`: exposes the Steppy relocation desk without listing other folders."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from steppy_agent.agent import root_agent  # noqa: E402,F401
