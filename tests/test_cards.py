"""The home card shows only what the listing states, grouped, and names what it leaves out."""
from steppy.facts import card_facts
from steppy.model import Listing


def home(**kw):
    base = dict(id="x:1", source="99acres", source_url="https://example.com/1", rent=30000, bhk=2,
                locality="HSR Layout")
    base.update(kw)
    return Listing(**base)


def test_portal_details_become_rows_and_key_facts():
    f = card_facts(home(sqft=1100, deposit=90000, pets=True, listed_by="owner",
                        details={"floor": 2, "total_floors": 5, "bathrooms": 2, "available_from": "2026-11-09",
                                 "water_supply": "24 Hours Available", "power_supply": "No/Rare Powercut",
                                 "maintenance": "₹3,000 monthly", "parking": "1 Covered"},
                        mentions=["lift", "car_parking", "gym"], amenities=["Gymnasium", "Swimming Pool"]))
    assert f["key"] == ["1,100 sq ft", "deposit ₹90,000", "floor 2 of 5", "2 bathrooms", "move in from 9 Nov"]
    assert f["rows"]["water"] == ["water 24 hours available"]
    assert f["rows"]["power"] == ["no or rare power cuts"]
    assert f["rows"]["maintenance"] == ["₹3,000 monthly"]
    assert f["rows"]["parking"] == ["1 covered parking"]          # the portal's field, not a repeat "car parking"
    assert f["amenities"] == ["Lift", "Gym", "Swimming pool"]      # "Gymnasium" folds into "Gym"
    assert f["rules"] == ["pets allowed", "listed by the owner"]
    assert f["missing"] == []


def test_what_the_listing_does_not_say_is_named_not_guessed():
    f = card_facts(home(amenities=["Lift"]))
    assert f["rows"] == {}
    assert f["missing"] == ["water supply", "maintenance", "parking", "power backup", "deposit", "pets"]


def test_amenities_that_answer_a_row_go_to_that_row():
    f = card_facts(home(source="sample", source_url=None, amenities=["Covered parking", "Water supply 24x7", "Power Back Up", "Gym"]))
    assert f["rows"]["parking"] == ["covered parking"]
    assert f["rows"]["water"] == ["water supply 24x7"]
    assert f["rows"]["power"] == ["power back up"]
    assert f["amenities"] == ["Gym"]
    assert "water supply" not in f["missing"] and "parking" not in f["missing"]


def test_cards_on_screen_carry_the_listing_facts_and_link():
    from steppy.sample_data import generate
    from steppy.search import Market
    from steppy.session import Session
    s = Session(Market(generate()))
    s.update_brief(anchor="Embassy Tech Village", bhk=[2], max_rent=30000)
    homes = s.picks_event()["homes"]
    assert homes and all("listing_says" in h and "source_url" in h for h in homes)
    assert all(set(h["listing_says"]) == {"key", "rows", "amenities", "rules", "missing"} for h in homes)
