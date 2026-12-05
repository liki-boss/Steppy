"""Scraper rows -> our listings: facts kept, people's details dropped, duplicates merged."""
from steppy.listings import dedupe, from_cliqtomedia, from_housing, parse_pets

CLIQ = {  # shape from cliqtomedia/india-property-listings docs
    "id": "x1", "site": "99acres", "listingId": "B93377100",
    "url": "https://www.99acres.com/2-bhk-...-spid-B93377100", "title": "2 BHK Flat for rent in Sarjapur, Bangalore",
    "listingType": "rent", "price": 32000, "areaSqft": 979, "bhk": 2, "furnishing": "Semi-Furnished",
    "locality": "Sarjapur", "city": "Bangalore", "latitude": 12.8776, "longitude": 77.7737,
    "amenities": ["Lift", "Gym"], "listedBy": "owner", "agencyName": "Some Agency", "tenantPreference": "Family",
    "deposit": 96000, "postedAt": "2026-11-20T08:40:01.000Z", "description": "Pet friendly society.",
}
HOUSING = {  # shape from themineworks/housing-com-scraper docs
    "title": "2 BHK Apartment", "listing_type": "rent", "bhk": 2, "price": 32500, "area_sqft": 1000,
    "address": "Sarjapur-Attibele Road, Bangalore", "city": "Bangalore", "latitude": 12.8777, "longitude": 77.7738,
    "amenities": ["Furnishing: Semi Furnished", "Build Up: 1000 sq.ft"], "posted_on": "2026-11-21T16:29:50Z",
    "listing_url": "https://housing.com/rent/123", "deposit": 100000,
}


def test_cliqtomedia_row():
    l = from_cliqtomedia(CLIQ)
    assert (l.rent, l.bhk, l.locality, l.furnishing, l.pets) == (32000, 2, "Sarjapur Road", "semi", True)
    assert l.tenant_pref == "family" and l.listed_by == "owner" and l.posted_at == "2026-11-20"
    assert l.source_url.startswith("https://www.99acres.com")
    assert "Some Agency" not in str(l.to_dict())  # no agency / person names stored


def test_housing_row():
    l = from_housing(HOUSING)
    assert (l.rent, l.bhk, l.locality, l.furnishing) == (32500, 2, "Sarjapur Road", "semi")
    assert l.amenities == []  # furnishing/area highlights are fields, not amenities


def test_sale_rows_and_junk_are_dropped():
    assert from_cliqtomedia({**CLIQ, "listingType": "buy"}) is None
    assert from_housing({**HOUSING, "price": None}) is None


def test_same_flat_on_two_portals_is_merged():
    merged = dedupe([from_cliqtomedia(CLIQ), from_housing(HOUSING)])
    assert len(merged) == 1
    assert merged[0].rent == 32000 and merged[0].also_on == ["housing"]


def test_housing_address_is_society_then_area():
    # real row shape seen on 2026-12-01: "Isha Misty Green, Chansandra" near Whitefield
    row = {**HOUSING, "address": "Isha Misty Green, Chansandra", "latitude": 12.979498, "longitude": 77.76696,
           "listing_url": "https://housing.com/rent/21521603-1625-sqft-3-bhk-apartment-on-rent-in-chansandra-bengaluru"}
    l = from_housing(row)
    assert (l.place, l.locality) == ("Chansandra", "Whitefield")


def test_1rk_bhk_read_from_url():
    row = {**HOUSING, "bhk": None, "address": "MHBCS Layout, BTM Layout",
           "listing_url": "https://housing.com/rent/21513002-250-sqft-1-rk-apartment-on-rent-in-btm-layout-bengaluru"}
    l = from_housing(row)
    assert l.bhk == 0 and l.locality == "BTM Layout"


def test_pets_parsing():
    assert parse_pets("No pets please") is False
    assert parse_pets("pets allowed") is True
    assert parse_pets("near metro") is None


# ---------- Facebook public-group posts: safeguards ----------
from steppy import checker  # noqa: E402
from steppy.listings import from_facebook, sanitize_facebook  # noqa: E402

FB_ROW = {  # shape of apify/facebook-groups-scraper output, with personal fields
    "url": "https://www.facebook.com/groups/flatsandflatmatesbangalorefacebook/permalink/1234567890/",
    "time": "2026-12-01T10:00:00.000Z", "groupTitle": "Flats and Flatmates Bangalore Without Brokers",
    "text": "2BHK available in HSR Layout sector 1, rent 32k, deposit 1.5 lakh, semi furnished. Direct owner. Call 9845012345",
    "user": {"name": "Some Person", "id": "100001"}, "profileUrl": "https://www.facebook.com/some.person",
    "topComments": [{"text": "interested", "profileName": "Another Person"}],
    "attachments": [{"thumbnail": "https://scontent.example/img.jpg", "ocrText": "Rent 32000 call 98450 12345"}],
}


def test_sanitize_drops_people_and_numbers():
    s = sanitize_facebook(FB_ROW)
    assert set(s) == {"url", "time", "group", "text", "image_text"}
    blob = str(s)
    for leak in ("Some Person", "Another Person", "some.person", "9845012345", "98450 12345", "scontent"):
        assert leak not in blob


def test_whole_home_offer_becomes_a_listing(monkeypatch):
    monkeypatch.setattr(checker, "_extract_gemini", lambda t: None)
    l = from_facebook(sanitize_facebook(FB_ROW))
    assert (l.source, l.rent, l.bhk, l.locality, l.listed_by) == ("facebook", 32000, 2, "HSR Layout", "owner")
    assert l.source_url == FB_ROW["url"] and l.id.startswith("facebook:")


def test_flatmates_and_seekers_are_skipped(monkeypatch):
    monkeypatch.setattr(checker, "_extract_gemini", lambda t: None)
    for text in ("Looking for a 2BHK in HSR under 30k", "Flatmate needed for 1 room in 3BHK in Bellandur, rent 15k",
                 "PG for gents in BTM, 8000 per month"):
        assert from_facebook(sanitize_facebook({**FB_ROW, "text": text, "attachments": []})) is None
