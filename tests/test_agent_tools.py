"""The ADK agent's tools, called the way ADK calls them (no model, no network)."""
import os

import pytest

os.environ.setdefault("STEPPY_DATA", os.path.join(os.path.dirname(__file__), "_no_data"))  # sample data

from google.genai import types  # noqa: E402

from steppy import checker  # noqa: E402
from steppy_agent import agent as A  # noqa: E402


class FakeContext:
    """Stands in for ADK's ToolContext: a state dict that persists, plus the user's message."""
    def __init__(self):
        self.state = {}
        self.user_content = None

    def say(self, text):
        self.user_content = types.Content(role="user", parts=[types.Part(text=text)])
        return self


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(checker, "_extract_gemini", lambda t: None)
    monkeypatch.setattr(A.COMMUTES, "enabled", lambda: False)


def test_brief_persists_across_turns_and_words_win():
    ctx = FakeContext()
    r1 = A.update_brief(ctx.say("I'm joining the Embassy Tech Village office, need a 2BHK"),
                        workplace="Embassy Tech Village", bhk=[2])
    r2 = A.update_brief(ctx.say("up to forty thousand"), budget=45000)  # model mis-heard; words win
    assert r1["count"] >= r2["count"] > 0
    assert ctx.state["brief"]["budget"] == 40000 and ctx.state["brief"]["bhk"] == [2]
    assert ctx.state["brief"]["anchor"]["name"] == "Embassy Tech Village"
    assert len(ctx.state["last_ids"]) == len(r2["top"]) <= 3


def test_results_carry_links_and_facts_come_from_the_shown_homes():
    ctx = FakeContext()
    r = A.update_brief(ctx.say("2BHK in Whitefield"), localities=["Whitefield"], bhk=[2])
    assert all("link" in t for t in r["top"])
    f = A.listing_fact(1, "rent", ctx.say("what's the rent of the first one?"))
    assert f["value"] == A.MARKET.by_id[ctx.state["last_ids"][0]].rent


def test_zero_gives_ways_out_and_area_market_works():
    ctx = FakeContext()
    r = A.update_brief(ctx.say("1BHK in Koramangala under 12k"), bhk=[1], localities=["Koramangala"], budget=12000)
    assert r["count"] == 0 and r["ways_out"]
    m = A.area_market("hsr", 2)
    assert m["locality"] == "HSR Layout" and "asking_by_bhk" in m


def test_check_listing_flags_scams():
    ctx = FakeContext()
    v = A.check_listing("2bhk Koramangala only 12000/- rent. Owner abroad, pay 10k token advance on GPay. "
                        "whatsapp 9845054321", ctx.say("is this legit?"))
    assert any("token" in f for f in v["flags"]) and "9845054321" not in str(v)


def test_agent_is_wired():
    assert A.root_agent.name == "steppy_relocation_desk"
    assert {t.__name__ for t in A.root_agent.tools} >= {"update_brief", "check_listing", "listing_fact"}
