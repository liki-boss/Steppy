"""Grounding audit: did every number Steppy spoke come from a tool (or from the tenant)?

Used by scripts/call_sim.py on real Gemini calls, and by the tests. It reads Steppy's output
transcript, turns spoken numbers into digits with the same word reader the brief uses, and
checks each rent, minute, day, percentage and count against every number the tools returned
in the conversation so far, plus what the tenant said themselves. Anything else is flagged.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from .reader import words_to_digits

_PATTERNS = [
    ("money", re.compile(r"(\d+)\s*(?:lakh|lakhs|lac)(?:\s*(?:and\s*)?(\d+)\s*thousand)?", re.I),
     lambda m: int(m.group(1)) * 100000 + int(m.group(2) or 0) * 1000),
    ("money", re.compile(r"(\d+)\s*thousand(?:\s*(?:and\s*)?(\d+)\s*hundred)?", re.I),
     lambda m: int(m.group(1)) * 1000 + int(m.group(2) or 0) * 100),
    ("money", re.compile(r"(\d+)\s*k\b", re.I), lambda m: int(m.group(1)) * 1000),
    ("money", re.compile(r"₹\s?(\d[\d,]*)|\b(\d{1,3}(?:,\d{3})+|\d{4,6})\b"),
     lambda m: int((m.group(1) or m.group(2)).replace(",", ""))),
    ("minutes", re.compile(r"(\d+)\s*(?:minutes?|mins?)\b", re.I), lambda m: int(m.group(1))),
    ("days", re.compile(r"(\d+)\s*days?\b", re.I), lambda m: int(m.group(1))),
    ("percent", re.compile(r"(\d+)\s*(?:percent|per cent|%)", re.I), lambda m: int(m.group(1))),
    ("months", re.compile(r"(\d+)\s*months?\b", re.I), lambda m: int(m.group(1))),
    ("count", re.compile(r"(\d+)\s*(?:homes?|listings?|places|options?|flats?|houses?|questions?|reports?)\b", re.I),
     lambda m: int(m.group(1))),
]


_UNIT = {"thousand": 1000, "k": 1000, "lakh": 100000, "lakhs": 100000, "lac": 100000}


def _spoken_forms(t: str) -> str:
    """The ways people round amounts out loud, as digits: 'a lakh and twenty thousand' -> '1 lakh 20 thousand',
    '37 and a half thousand' -> '37500', '1 point 2 lakh' -> '120000', 'half a lakh' -> '50000'."""
    t = re.sub(r"\bhalf\s+a\s+(lakh|lac)\b", "50000", t, flags=re.I)
    t = re.sub(r"\b(?:a|one)\s+(lakh|lac|thousand)\b", r"1 \1", t, flags=re.I)
    t = re.sub(r"(\d+)\s+and\s+a\s+half\s+(thousand|k|lakhs?|lac)\b",
               lambda m: str(int(m.group(1)) * _UNIT[m.group(2).lower()] + _UNIT[m.group(2).lower()] // 2), t, flags=re.I)
    t = re.sub(r"(\d+)\s*(?:point|\.)\s*(\d)\s*(lakhs?|lac)\b",
               lambda m: str(int(m.group(1)) * 100000 + int(m.group(2)) * 10000), t, flags=re.I)
    return t


def spoken_numbers(text: str) -> list[tuple[str, int, str]]:
    """(kind, value, phrase) for each checkable number in what Steppy said."""
    t = _spoken_forms(words_to_digits(text or ""))
    out, taken = [], []
    for kind, rx, val in _PATTERNS:
        for m in rx.finditer(t):
            if any(a <= m.start() < b for a, b in taken):
                continue                     # "37 thousand 5 hundred" is one amount, not two
            try:
                v = val(m)
            except (TypeError, ValueError):
                continue
            if kind == "money" and v < 1000:
                continue
            taken.append((m.start(), m.end()))
            out.append((kind, v, m.group(0)))
    return out


def known_numbers(results: Iterable[Any], tenant_said: Iterable[str] = ()) -> set[int]:
    """Every number in the tool results (values, numbers inside strings, list lengths) and in the
    tenant's own words."""
    nums: set[int] = set()

    def walk(x):
        if isinstance(x, bool):
            return
        if isinstance(x, (int, float)):
            nums.add(int(round(x)))
        elif isinstance(x, str):
            for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", x):
                try:
                    nums.add(int(round(float(m.group(0).replace(",", "")))))
                except ValueError:
                    pass
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            nums.add(len(x))
            for v in x:
                walk(v)

    for r in results:
        walk(r)
    for said in tenant_said:
        for _, v, _ in spoken_numbers(said):
            nums.add(v)
        for m in re.finditer(r"\d+", words_to_digits(said)):
            nums.add(int(m.group(0)))
    return nums


def audit(steppy_text: str, results: Iterable[Any], tenant_said: Iterable[str] = ()) -> list[str]:
    """Phrases with numbers that no tool returned and the tenant didn't say. Empty = grounded."""
    known = known_numbers(list(results), list(tenant_said))
    bad = []
    for kind, v, phrase in spoken_numbers(steppy_text):
        if v in known:
            continue
        if kind == "money" and any(abs(v - k) <= 500 for k in known if k >= 1000):
            continue                         # "about forty-one thousand" for ₹41,000 or ₹40,750
        if kind == "count" and v <= 3:
            continue                         # "two options", "three homes": the picks on screen
        bad.append(phrase)
    return bad


def results_of(tool_log: list) -> list:
    return [json.loads(json.dumps(r, default=str)) for _, _, r in tool_log]
