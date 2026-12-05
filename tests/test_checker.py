"""The deal checker on pasted posts, with the plain-code reader (no model, no network)."""
from datetime import date

import pytest

from steppy import checker
from steppy.model import Anchor, Brief
from steppy.places import WORKPLACES
from steppy.sample_data import generate
from steppy.search import Market


@pytest.fixture(autouse=True)
def no_model(monkeypatch):
    monkeypatch.setattr(checker, "_extract_gemini", lambda text: None)


@pytest.fixture(scope="module")
def market():
    return Market(generate(), today=date(2026, 12, 1),
                  paid_index={("HSR Layout", 2): {"paid_median": 35750, "reports": 18, "source": "test index"}})


def brief():
    lat, lng, _ = WORKPLACES["Embassy Tech Village"]
    return Brief(bhk=[2], budget=40000, pets=True, anchor=Anchor("Embassy Tech Village", lat, lng))


GOOD = ("Fully furnished 2BHK in HSR Layout sector 2 near 27th main. Rent 38k, deposit 2 lakhs, maintenance 3k. "
        "Pets not allowed. Only for family. Direct owner, no brokers. Call 9845012345")
SCAM = ("URGENT!! 2bhk Koramangala 5th block only 12000/- rent. Owner abroad, pay 10k token advance on GPay to "
        "block the flat, keys couriered. whatsapp +91 98450 54321")


def test_reads_the_facts(market):
    v = checker.check(GOOD, market, brief())
    f = v["facts"]
    assert (f["rent"], f["bhk"], f["deposit"], f["pets_allowed"], f["tenant_preference"], f["posted_by"]) == \
        (38000, 2, 200000, False, "family", "owner")
    assert v["area"] == "HSR Layout"


def test_numbers_are_removed_from_what_we_return(market):
    for text in (GOOD, SCAM):
        v = checker.check(text, market, brief())
        assert "9845012345" not in str(v) and "98450 54321" not in str(v)


def test_paid_vs_asking_and_brief_conflict(market):
    v = checker.check(GOOD, market, brief())
    assert any("35,750" in w for w in v["watch"])                     # renters report paying less
    assert {"label": "no pets", "ok": False} in v["brief"]            # breaks the tenant's must-have


def test_scam_signals(market):
    v = checker.check(SCAM, market, brief())
    assert v["facts"]["rent"] == 12000                                # not the ₹10k token
    text = " ".join(v["flags"])
    assert "token" in text and "away" in text and "courier" in text


def test_someone_looking_is_not_a_listing(market):
    v = checker.check("Looking for a 1BHK near Bellandur under 20k, moving in Jan", market, brief())
    assert v["flags"] and "doesn't look like a home on offer" in v["flags"][0]
