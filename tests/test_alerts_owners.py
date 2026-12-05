"""Saved searches pick up only new matching homes; owner listings price against the market."""
from datetime import date

from steppy.alerts import Alerts
from steppy.model import Brief, Listing
from steppy.owners import OwnerListings, draft_listing
from steppy.sample_data import generate
from steppy.search import Market


def test_alert_reports_only_new_matching_homes(tmp_path):
    base = generate()
    m1 = Market(base, today=date(2026, 12, 1))
    al = Alerts(tmp_path / "alerts.json")
    b = Brief(bhk=[2], localities=["HSR Layout"], budget=60000)
    aid = al.save(b, m1)
    fresh = Listing(id="housing:new1", source="housing", source_url="https://housing.com/rent/new1",
                    rent=42000, bhk=2, locality="HSR Layout")
    noise = Listing(id="housing:new2", source="housing", source_url="https://housing.com/rent/new2",
                    rent=42000, bhk=3, locality="HSR Layout")
    m2 = Market(base + [fresh, noise], today=date(2026, 12, 1))
    assert al.refresh(m2)[aid] == 1
    got = al.get(aid, m2)
    assert [h["id"] for h in got["homes"]] == ["housing:new1"]
    al.mark_seen(aid)
    assert al.get(aid, m2)["new_count"] == 0
    assert al.refresh(m2)[aid] == 0


def test_owner_draft_asks_for_missing_then_prices(tmp_path):
    m = Market(generate(), today=date(2026, 12, 1))
    r = draft_listing({"bhk": 2}, m)
    assert not r["ready"] and "rent" in r["missing"] and "locality" in r["missing"]
    r = draft_listing({"bhk": 2, "rent": 45000, "locality": "hsr", "pets_allowed": True}, m)
    assert r["ready"] and r["draft"]["locality"] == "HSR Layout"
    assert r["advice"]["asking_median"] > 0 and "similar 2BHKs in HSR Layout ask less" in r["advice"]["position"]


def test_owner_listing_is_searchable_and_contact_is_private(tmp_path):
    store = OwnerListings(tmp_path / "owners.json")
    m = Market(generate(), today=date(2026, 12, 1))
    d = draft_listing({"bhk": 1, "rent": 21000, "locality": "Bellandur", "furnishing": "semi"}, m)["draft"]
    saved = store.publish(d, "owner@example.com")
    m2 = Market(store.listings() + m.listings, today=date(2026, 12, 1))
    hits = m2.matching(Brief(bhk=[1], localities=["Bellandur"], budget=22000))
    assert saved["id"] in [l.id for l in hits]
    assert "owner@example.com" not in str(m2.by_id[saved["id"]].to_dict())   # not on the listing itself
    assert store.contact(saved["id"]) == "owner@example.com"
