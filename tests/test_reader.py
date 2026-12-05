"""What the tenant says -> what the brief records. Phrasings come from how people actually talk."""
import pytest

from steppy.model import Brief
from steppy.reader import apply, read


def r(text):
    ch = read(text)
    return {k: (v.name if hasattr(v, "name") else v) for k, v in ch.set.items()}, ch


@pytest.mark.parametrize("text,budget,flex", [
    ("under twenty-five", 25000, False),
    ("one bedroom, under twenty-five, and I've got a dog", 25000, False),
    ("around 30k", 30000, True),
    ("budget is ₹25,000", 25000, False),
    ("between 20 and 25 thousand", 25000, False),
    ("Koramangala mein 2BHK chahiye, 30 ke andar", 30000, False),
    ("do bhk under pachees hazaar", 25000, False),
    ("ondu bhk ippattu saavira", 20000, False),
    ("my budget is 2.5 lakh", 250000, False),
    ("deposit 1 lakh, rent 22k", 22000, False),
    ("rent 18000 and deposit 50000", 18000, False),
    ("something for 28,500 or so", 28500, True),
])
def test_budget(text, budget, flex):
    s, _ = r(text)
    assert s.get("budget") == budget
    assert s.get("budget_flexible") == flex


@pytest.mark.parametrize("text", [
    "it is 5 km from office", "a 3 bhk", "within 20 minutes", "on the 12th floor", "for 2 people",
    "I do want a balcony",
])
def test_not_money(text):
    s, _ = r(text)
    assert "budget" not in s


@pytest.mark.parametrize("text,bhk", [
    ("one bedroom", [1]), ("2BHK", [2]), ("2 or 3 bhk", [2, 3]), ("a 1RK is fine", [0]),
    ("do bhk", [2]), ("single bedroom flat", [1]), ("three bedrooms", [3]),
])
def test_bhk(text, bhk):
    s, _ = r(text)
    assert s.get("bhk") == bhk


def test_english_do_is_not_two():
    s, _ = r("I do want something near Manyata")
    assert "bhk" not in s and "budget" not in s


def test_areas_and_negation():
    s, _ = r("not Whitefield, maybe HSR or Bellandur")
    assert set(s["localities"]) == {"HSR Layout", "Bellandur"}
    assert s["exclude_localities"] == ["Whitefield"]
    s, _ = r("no flats in Whitefield please")
    assert "localities" not in s and s["exclude_localities"] == ["Whitefield"]
    s, _ = r("I prefer HSR, not BTM")
    assert s["localities"] == ["HSR Layout"] and s["exclude_localities"] == ["BTM Layout"]


def test_spelling_slips():
    s, _ = r("something in Kormangala")
    assert s["localities"] == ["Koramangala"]


def test_workplace_anchor_and_commute():
    s, _ = r("I just joined a company at Embassy Tech Village, within 20 minutes please")
    assert s["anchor"] == "Embassy Tech Village"
    assert s["max_commute_min"] == 20
    assert "localities" not in s


def test_furnishing_must_vs_nice():
    s, _ = r("fully furnished")
    assert s["furnishing"] == "furnished" and s["furnishing_must"] is True
    s, _ = r("semi furnished would be nice")
    assert s["furnishing"] == "semi" and s["furnishing_must"] is False


def test_question_about_a_listing_is_not_a_preference():
    s, _ = r("wait, is the second one furnished?")
    assert s == {}


def test_who_and_owner():
    s, _ = r("it's me and my wife, owner only please, no brokerage")
    assert s["tenant"] == "family" and s["owner_only"] is True
    s, _ = r("just me and two flatmates")
    assert s["tenant"] == "bachelor"


def test_removals_and_reset():
    _, ch = r("budget doesn't matter, anywhere is fine")
    assert {"budget", "localities"} <= ch.clear
    _, ch = r("I don't have any pets")
    assert "pets" in ch.clear and "pets" not in ch.set
    _, ch = r("let's start over")
    assert ch.reset


def test_apply_holds_across_turns():
    b = Brief()
    for line in ["I work at Embassy Tech Village", "one bedroom under twenty five", "I've got a dog",
                 "maybe Bellandur", "also HSR", "5k more"]:
        b = apply(b, read(line))
    assert b.bhk == [1] and b.budget == 30000 and b.pets is True
    assert b.anchor.name == "Embassy Tech Village"
    assert b.localities == ["Bellandur", "HSR Layout"]
    b = apply(b, read("actually anywhere is fine, and budget doesn't matter"))
    assert b.localities == [] and b.budget is None and b.bhk == [1]
    b = apply(b, read("start over"))
    assert b.is_empty()
