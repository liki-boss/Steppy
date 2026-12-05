"""A whole conversation through the agent's tools, the way Gemini would drive it."""
from datetime import date

import pytest

from steppy.live import offline_reply, run_tool
from steppy.sample_data import generate
from steppy.search import Market
from steppy.session import Session


@pytest.fixture()
def s():
    return Session(Market(generate(), today=date(2026, 12, 1)))


def say(s, text, **model_args):
    """Tenant speaks (transcript arrives), then the model calls update_brief."""
    s.hear(text)
    out = run_tool(s, "update_brief", model_args)
    s.end_turn()
    return out


def test_conversation_narrows_and_never_dead_ends(s):
    total = len(s.market.listings)
    r1 = say(s, "I just joined a company at Embassy Tech Village, within 30 minutes")
    r2 = say(s, "one bedroom, under twenty-five")
    r3 = say(s, "and I've got a dog")
    assert total > r1["count"] > r2["count"] > r3["count"] > 0
    assert len(r3["top"]) == min(3, r3["count"])
    assert s.trail[0] == total and s.trail[-1] == r3["count"]
    # Every pick the model would speak about has reasons drawn from data
    for t in r3["top"]:
        assert t["reasons"] and "pets allowed" in t["reasons"]


def test_words_win_over_the_model_on_numbers(s):
    out = say(s, "budget is twenty five thousand", budget=35000)  # model mis-heard
    assert s.brief.budget == 25000
    assert any("25,000" in c for c in out["brief"])


def test_model_fills_what_words_did_not_say(s):
    say(s, "somewhere quiet near my office", workplace="Manyata Tech Park", nice_to_have=["quiet"])
    assert s.brief.anchor.name == "Manyata Tech Park"
    assert "quiet" in s.brief.nice


def test_unknown_place_asks_back(s):
    out = say(s, "near my office", workplace="Moonbase Alpha")
    assert s.brief.anchor is None
    assert any("Ask which area" in n for n in out["notes"])


def test_zero_offers_ways_out_and_reply_never_says_no_results(s):
    out = say(s, "1BHK in Koramangala under 12k")
    assert out["count"] == 0 and out["ways_out"]
    reply = offline_reply(out)
    assert "no results" not in reply.lower()
    assert any(w["say"].split(" (")[0] in reply for w in out["ways_out"][:2])


def test_listing_fact_never_invents(s):
    say(s, "2BHK in Whitefield")
    for field in ("furnishing", "pets", "parking", "deposit", "swimming pool"):
        r = run_tool(s, "listing_fact", {"rank": 1, "field": field})
        l = s.market.by_id[s.last_ids[0]]
        if r["value"] == "not listed":
            continue
        if field == "pets":
            assert l.pets is not None
        if field == "deposit":
            assert r["value"] == l.deposit
    assert run_tool(s, "listing_fact", {"rank": 9, "field": "rent"}).get("error")


def test_chip_removal_widens(s):
    say(s, "2BHK in HSR under 40k, owners only")
    before = s.market.count(s.brief)
    s.remove("owner_only")
    assert s.market.count(s.brief) >= before and not s.brief.owner_only
