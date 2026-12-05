"""The 'sounds like a person' checks used by the evals."""
from steppy.style import repeated_lines, style_issues


def test_natural_replies_pass():
    assert style_issues([
        "Oh nice, Manyata's a good spot. Roughly what rent are you thinking?",
        "Okay, around twenty-five. There's a 1BHK in Thanisandra that fits, about fifteen minutes by bike.",
        "Sure, no rush. It'll be on screen whenever you're ready.",
    ]) == []


def test_robotic_habits_are_caught():
    issues = " | ".join(style_issues([
        "Got it, a 2BHK. Let me check the listings for you.",
        "Got it, I'm here to help. Which area? What budget? Pets?",
    ]))
    for bit in ("narrates a lookup", "stock phrase", "3 questions", "open the same way", "got it"):
        assert bit in issues, bit


def test_long_turns_are_caught():
    assert "too long" in style_issues(["word " * 80])[0]


def test_scripted_line_across_conversations():
    line = "that's not really my thing but tell me about your move"
    convos = {f"c{i}": ([f"question {i}"], [line]) for i in range(3)}
    convos["echo"] = (["2BHK in Whitefield under 35k"], ["a 2BHK in Whitefield under thirty-five thousand"])
    hits = repeated_lines(convos)
    assert len(hits) == 1 and "3 conversations" in hits[0]
