"""Broker behaviour: answers come from the listing or go to the owner, negotiation advice comes
from market numbers, and the streaming plumbing keeps replies fast and the conversation going."""
import json
import time
from datetime import date

import pytest

from steppy.commute import Commutes
from steppy.facts import details_from_text, find_mentions, topics_for
from steppy.grounding import audit
from steppy.live import SessionStore, live_config, run_tool
from steppy.model import Anchor, Listing
from steppy.sample_data import generate
from steppy.search import Market
from steppy.session import Session

TODAY = date(2026, 12, 1)


def home(**kw) -> Listing:
    base = dict(id="t:1", source="99acres", source_url="https://example.test/1", rent=40000, bhk=2,
                locality="HSR Layout", posted_at="2026-10-20", sqft=1100)
    base.update(kw)
    return Listing(**base)


def market_with(target: Listing, comps: int = 8, comp_rent: int = 34000) -> Market:
    others = [home(id=f"c:{i}", rent=comp_rent + 500 * i, deposit=comp_rent * 3, posted_at="2026-11-25")
              for i in range(comps)]
    return Market([target] + others, today=TODAY)


def session_on(target: Listing, **kw) -> Session:
    s = Session(market_with(target, **kw))
    s.last_ids = [target.id]
    return s


# ---------- what the listing says ----------

def test_mentions_respect_negation_and_tech_parks():
    assert "lift" not in find_mentions("Independent house, no lift, 2nd floor")
    assert "lift" in find_mentions("Lift, power backup and security")
    assert "garden" not in find_mentions("Walkable to Bagmane Tech Park")
    assert "power_backup" in find_mentions("power back up available")
    assert "negotiable" in find_mentions("demanding 38,500 and is negotiable")


def test_housing_template_details():
    d = details_from_text("It is located on floor 1 out of a total 13 floors. It has 2 bedrooms and 2 bathroom. "
                          "It also has 1 balcony. It is a East facing Apartment.")
    assert d == {"floor": 1, "total_floors": 13, "bathrooms": 2, "balconies": 1, "facing": "East"}


def test_area_safety_is_not_answered_by_building_security():
    assert "area_safety" in topics_for("is the area safe at night")
    assert "security" not in topics_for("is the area safe at night")


# ---------- questions: listing first, owner otherwise, never a guess ----------

def test_answer_from_listing_carries_the_listing_fact():
    s = session_on(home(details={"parking": "1 Covered", "floor": 3, "total_floors": 14}, mentions=["power_backup"]))
    r = run_tool(s, "ask_about_home", {"rank": 1, "question": "Is there parking and power backup? Which floor?"})
    assert "parking: 1 Covered" in r["listing_says"]
    assert "mentions power backup" in r["listing_says"]
    assert "floor 3 of 14" in r["listing_says"]
    assert "not_on_listing" not in r and not s.owner_qs


def test_unknown_goes_to_owner_never_invented():
    s = session_on(home())
    r = run_tool(s, "ask_about_home", {"rank": 1, "question": "Is there 24 hour water? Can I cook non-veg?"})
    assert "listing_says" not in r
    assert len(r["not_on_listing"]) == 2 and len(s.owner_qs["t:1"]) == 2
    # a question no topic covers is kept in the tenant's own words
    r = run_tool(s, "ask_about_home", {"rank": 1, "question": "can my mother stay for a month"})
    assert "Can my mother stay for a month?" in s.owner_qs["t:1"] or r["not_on_listing"]
    # asking again doesn't duplicate
    run_tool(s, "ask_about_home", {"rank": 1, "question": "what about water"})
    assert len(s.owner_qs["t:1"]) == len(set(s.owner_qs["t:1"]))


def test_listing_fact_routes_unknowns_to_the_owner():
    s = session_on(home())
    r = run_tool(s, "listing_fact", {"rank": 1, "field": "maintenance"})
    assert r["value"] == "not listed" and r["added_for_owner"]


def test_owner_questions_tenant_first_then_open_checks():
    s = session_on(home(deposit=120000, listed_by="agent", details={"maintenance": "₹3,000 monthly"}))
    run_tool(s, "ask_about_home", {"rank": 1, "question": "is non veg ok?"})
    q = run_tool(s, "owner_questions", {"rank": 1})
    assert q["questions"][0] == "Is non-vegetarian cooking allowed?"
    text = " ".join(q["questions"]).lower()
    assert "deposit" not in text            # the listing states it
    assert "maintenance" not in text        # the listing states it
    assert "brokerage" in text              # agent-listed
    assert "lock-in" in text                # never on listings
    assert "99acres" in q["how_to_reach"] and q["message"].startswith("Hi, I saw your")
    assert len(q["questions"]) <= 8


def test_owner_listed_on_steppy_points_to_contact_button():
    s = session_on(home(source="steppy", source_url=None))
    assert "Contact owner" in run_tool(s, "owner_questions", {"rank": 1})["how_to_reach"]


# ---------- negotiation: numbers only ----------

def test_overpriced_old_listing_has_room_and_a_grounded_offer():
    s = session_on(home(rent=46000, posted_at="2026-09-15", mentions=["negotiable"]))
    n = run_tool(s, "negotiate", {"rank": 1})
    assert n["room_to_negotiate"] == "good"
    assert n["suggested_opening_offer"] < n["reasonable_to_settle_near"] < n["asking"]
    assert n["suggested_opening_offer"] >= 46000 * 0.88 - 500
    assert any("negotiable" in e["fact"] for e in n["evidence"])
    assert "₹" + f"{n['suggested_opening_offer']:,}" in n["say_to_owner"]
    assert "owner" in n["careful"] and "token" in n["careful"]


def test_fair_fresh_listing_gets_no_rent_offer():
    s = session_on(home(rent=33000, posted_at="2026-11-29"), comp_rent=34000)
    n = run_tool(s, "negotiate", {"rank": 1})
    assert n["room_to_negotiate"] == "little" and "suggested_opening_offer" not in n
    assert "deposit" in n["say_to_owner"]


def test_high_deposit_is_a_lever():
    s = session_on(home(rent=40000, deposit=400000))
    levers = " ".join(run_tool(s, "negotiate", {"rank": 1})["levers"])
    assert "10 months" in levers and "3 months" in levers


def test_negotiation_numbers_all_trace_to_evidence_or_asking():
    s = session_on(home(rent=46000, posted_at="2026-09-15"))
    n = run_tool(s, "negotiate", {"rank": 1})
    assert audit(n["say_to_owner"], [n]) == []


# ---------- grounding audit ----------

def test_audit_flags_invented_numbers_only():
    results = [{"top": [{"home": "2BHK in HSR Layout, ₹38,000", "minutes_by_bike": 22}], "count": 14}]
    assert audit("There's a two BHK for thirty-eight thousand, about twenty-two minutes away. 14 homes fit.", results) == []
    assert audit("Similar flats go for thirty-two thousand.", results) == ["32 thousand"]
    assert audit("Your forty thousand budget works.", results, ["my budget is 40k"]) == []


# ---------- speed and continuity ----------

def test_search_is_reused_for_the_cards():
    s = Session(Market(generate(), today=TODAY))
    calls = {"n": 0}
    real = s.market.search

    def counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    s.market.search = counting
    s.hear("2BHK in Whitefield")
    run_tool(s, "update_brief", {})
    s.picks_event()
    assert calls["n"] == 1


def test_slow_maps_never_holds_the_reply(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "test")
    c = Commutes(tmp_path / "cache.json")

    def slow(todo, anchor, mode):
        time.sleep(1.0)
        for h in todo:
            c.cache[c._key(h, anchor, mode)] = 25

    c._fetch = slow
    h = home(lat=12.91, lng=77.64)
    t0 = time.perf_counter()
    assert c.minutes([h], Anchor("ETV", 12.95, 77.69), wait=0.1) == {}
    assert time.perf_counter() - t0 < 0.5
    time.sleep(1.1)  # it finished in the background: the next search has it
    assert c.minutes([h], Anchor("ETV", 12.95, 77.69), wait=0.1) == {"t:1": 25}


def test_session_store_resumes_by_id():
    store = SessionStore()
    s = Session(Market(generate(), today=TODAY))
    store.put("abc", s)
    assert store.get("abc", "tenant") is s
    assert store.get("abc", "owner") is None and store.get("", "tenant") is None


def test_live_config_streams_with_barge_in_and_resumption():
    s = Session(Market(generate(), today=TODAY))
    s.resume_handle = "h1"
    cfg = live_config(s)
    aad = cfg.realtime_input_config.automatic_activity_detection
    assert aad.silence_duration_ms <= 600 and aad.prefix_padding_ms <= 200
    assert cfg.realtime_input_config.activity_handling.name == "START_OF_ACTIVITY_INTERRUPTS"
    assert cfg.session_resumption.handle == "h1"
    assert cfg.context_window_compression.sliding_window is not None
    names = {f.name for f in cfg.tools[0].function_declarations}
    assert {"ask_about_home", "owner_questions", "negotiate"} <= names


def test_recap_names_brief_homes_and_questions():
    s = session_on(home())
    s.brief.bhk = [2]
    run_tool(s, "ask_about_home", {"rank": 1, "question": "water?"})
    r = s.recap()
    assert "2BHK" in r and "Homes on screen" in r and "1 question is noted" in r
    json.dumps(r)


def test_amounts_rounded_the_way_people_say_them_are_still_checked():
    from steppy.grounding import spoken_numbers
    said = {"about thirty-seven and a half thousand": 37500, "a lakh and twenty thousand": 120000,
            "one point two lakh": 120000, "half a lakh": 50000, "around 33k": 33000}
    for text, value in said.items():
        assert [v for _, v, _ in spoken_numbers(text)] == [value], text
    results = [{"median": 37500, "deposit": 120000}]
    assert audit("Similar homes ask about thirty-seven and a half thousand, deposit a lakh and twenty thousand.", results) == []
    assert audit("Similar homes ask about forty-two and a half thousand.", results) == ["42500"]
