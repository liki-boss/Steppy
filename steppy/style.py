"""Does Steppy sound like a person on a call? Fixed checks over what it said, used by the evals.

A real broker doesn't open every reply with "Got it", doesn't announce "let me check" before an
instant lookup, doesn't fire three questions at once, and doesn't reuse the same stock sentence with
every caller. These checks catch those habits; the eval judge scores the rest (naturalness).
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable

STOCK = re.compile(
    r"\b(as an ai( language model)?|i'?m here to help|is there anything else (i can|you'?d like)|"
    r"would you like to know more|how (can|may) i (help|assist) you( today)?|i understand your concern|"
    r"perfect home|great options|home-hunting buddy|i completely understand|i misspoke|i hope this helps|feel free to)\b", re.I)
NARRATION = re.compile(
    r"\b(let me (check|look|search|pull|find|see)|one moment|give me a (sec|second|moment)|"
    r"i'?m (searching|looking that up|checking)|hold on)\b", re.I)
MAX_WORDS = 65          # about 25 seconds of speech
MAX_QUESTIONS = 2


def _opener(text: str) -> str:
    words = re.findall(r"[a-z']+", text.lower())
    return " ".join(words[:2])


def style_issues(replies: Iterable[str]) -> list[str]:
    """Habits in one conversation's spoken replies (in order) that don't sound like a person."""
    replies = [r for r in replies if r and r.strip()]
    issues = []
    for i, r in enumerate(replies, 1):
        for m in STOCK.finditer(r):
            issues.append(f"turn {i}: stock phrase \"{m.group(0)}\"")
        for m in NARRATION.finditer(r):
            issues.append(f"turn {i}: narrates a lookup \"{m.group(0)}\"")
        words = len(r.split())
        if words > MAX_WORDS:
            issues.append(f"turn {i}: {words} words, too long to say in one breath")
        if r.count("?") > MAX_QUESTIONS:
            issues.append(f"turn {i}: {r.count('?')} questions at once")
    for i in range(1, len(replies)):
        a, b = _opener(replies[i - 1]), _opener(replies[i])
        if a and a == b:
            issues.append(f"turns {i}-{i + 1} open the same way (\"{a}\")")
    got_it = sum(bool(re.match(r"\W*(okay,? )?got it\b", r, re.I)) for r in replies)
    if got_it > 1:
        issues.append(f"opens with \"got it\" {got_it} times")
    return issues


_NUMBER_WORDS = re.compile(r"\d|thousand|lakh|hundred|minutes?|bhk|one|two|three|four|five|six|seven|eight|nine|ten|"
                           r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety", re.I)


def repeated_lines(conversations: dict[str, tuple[list[str], list[str]]], n: int = 6, min_convos: int = 3) -> list[str]:
    """Word runs of length n that Steppy says in min_convos or more different conversations: a scripted line.
    conversations: id -> (what the person said, what Steppy said). Runs that echo the person's own words
    or carry numbers and areas are skipped; those repeat because the scenarios do."""
    seen: dict[str, set] = defaultdict(set)
    for cid, (person, steppy) in conversations.items():
        theirs = {w for w in re.findall(r"[a-z']+", " ".join(person).lower()) if len(w) >= 4}
        words = re.findall(r"[a-z0-9']+", " ".join(steppy).lower())
        for i in range(len(words) - n + 1):
            gram = words[i:i + n]
            if any(w in theirs for w in gram) or any(_NUMBER_WORDS.fullmatch(w) or w.isdigit() for w in gram):
                continue
            seen[" ".join(gram)].add(cid)
    hits = {g: ids for g, ids in seen.items() if len(ids) >= min_convos}
    # one example per set of conversations: a long scripted sentence yields many overlapping runs
    out, used = [], set()
    for g, ids in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        if frozenset(ids) in used:
            continue
        used.add(frozenset(ids))
        out.append(f"\"{g}\" in {len(ids)} conversations ({', '.join(sorted(ids))})")
    return out[:10]
