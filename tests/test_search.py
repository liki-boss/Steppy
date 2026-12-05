"""User-visible guarantees of search: must-haves are never broken, and nothing ends at zero."""
import random
from datetime import date

import pytest

from steppy.model import Anchor, Brief
from steppy.places import LOCALITIES, WORKPLACES
from steppy.sample_data import generate
from steppy.search import Market, commute_minutes

TODAY = date(2026, 12, 1)


@pytest.fixture(scope="module")
def market():
    return Market(generate(), today=TODAY)


def breaks_a_must(l, b):
    """Independent re-statement of the must-have rules (not calling Market.fails)."""
    if b.bhk and l.bhk not in b.bhk:
        return "bhk"
    if b.budget is not None and l.rent > b.budget * (1.2 if b.budget_flexible else 1.0) + 0.5:
        return "budget"
    if b.localities and l.locality not in b.localities:
        return "area"
    if l.locality in b.exclude_localities:
        return "excluded area"
    if b.pets and l.pets is not True:
        return "pets"
    if b.furnishing and b.furnishing_must and l.furnishing != b.furnishing:
        return "furnishing"
    if b.tenant and l.tenant_pref not in (None, b.tenant):
        return "tenant"
    if b.owner_only and l.listed_by != "owner":
        return "owner"
    if b.max_commute_min and b.anchor:
        m = commute_minutes(l, b)
        if m is None or m > b.max_commute_min:
            return "commute"
    return None


def random_brief(rng):
    b = Brief()
    if rng.random() < 0.7:
        b.bhk = rng.sample([0, 1, 2, 3], rng.choice([1, 1, 2]))
    if rng.random() < 0.7:
        b.budget = rng.choice([12000, 18000, 22000, 25000, 30000, 45000, 70000])
        b.budget_flexible = rng.random() < 0.4
    if rng.random() < 0.5:
        b.localities = rng.sample(sorted(LOCALITIES), rng.choice([1, 2]))
    if rng.random() < 0.2:
        b.exclude_localities = rng.sample(sorted(LOCALITIES), 2)
    if rng.random() < 0.5:
        name = rng.choice(sorted(WORKPLACES))
        lat, lng, _ = WORKPLACES[name]
        b.anchor = Anchor(name, lat, lng)
        if rng.random() < 0.5:
            b.max_commute_min = rng.choice([15, 25, 40])
    b.pets = rng.random() < 0.3
    if rng.random() < 0.5:
        b.furnishing = rng.choice(["furnished", "semi", "unfurnished"])
        b.furnishing_must = rng.random() < 0.5
    if rng.random() < 0.3:
        b.tenant = rng.choice(["family", "bachelor"])
    b.owner_only = rng.random() < 0.3
    if rng.random() < 0.3:
        b.nice = rng.sample(["parking", "gym", "balcony", "lift"], 2)
    return b


def test_must_haves_are_never_broken(market):
    rng = random.Random(42)
    checked = 0
    for _ in range(600):
        b = random_brief(rng)
        res = market.search(b, n=10)
        assert res.count == sum(1 for l in market.listings if breaks_a_must(l, b) is None)
        for p in res.picks:
            assert breaks_a_must(p.listing, b) is None, (b, p.listing)
            checked += 1
    assert checked > 500  # the test must actually see results


def test_count_falls_as_the_tenant_talks(market):
    b = Brief()
    counts = [market.count(b)]
    lat, lng, _ = WORKPLACES["Embassy Tech Village"]
    b.anchor = Anchor("Embassy Tech Village", lat, lng)
    b.max_commute_min = 35
    counts.append(market.count(b))
    b.bhk = [1]
    counts.append(market.count(b))
    b.budget = 25000
    counts.append(market.count(b))
    assert counts == sorted(counts, reverse=True) and counts[-1] > 0


def test_zero_results_always_offers_a_way_out(market):
    rng = random.Random(7)
    zeros = 0
    for _ in range(800):
        b = random_brief(rng)
        if market.count(b) == 0 and (b.budget or b.localities or b.pets or b.owner_only or b.bhk
                                     or (b.furnishing and b.furnishing_must) or b.max_commute_min):
            zeros += 1
            opts = market.relax(b)
            # Every option it offers must really bring homes back
            for o in opts:
                assert o["count"] > 0
    assert zeros > 20


def test_relax_example(market):
    b = Brief(bhk=[1], budget=12000, localities=["Koramangala"])
    assert market.count(b) == 0
    opts = market.relax(b)
    assert opts, "Steppy must never stop at zero here"
    assert any("budget" in o["change"] or "localities" in o["change"] for o in opts)


def test_reasons_are_true(market):
    lat, lng, _ = WORKPLACES["Embassy Tech Village"]
    b = Brief(bhk=[1], budget=25000, anchor=Anchor("Embassy Tech Village", lat, lng), pets=True)
    res = market.search(b)
    for p in res.picks:
        if "pets allowed" in p.reasons:
            assert p.listing.pets is True
        if p.minutes is not None:
            assert f"about {p.minutes} min" in " ".join(p.reasons + p.tradeoffs)
        for t in p.tradeoffs:
            if "over your" in t:
                assert p.listing.rent > b.budget


def test_area_market_cheaper_nearby_is_cheaper(market):
    info = market.area_market("Koramangala", 1)
    mine = info["asking_by_bhk"]["1BHK"]["median"]
    for c in info.get("cheaper_nearby", []):
        assert c["median"] < mine


def test_ways_out_always_add_homes(market):
    """A suggestion must bring back more homes than are on screen, including for 'around' budgets."""
    rng = random.Random(11)
    for _ in range(400):
        b = random_brief(rng)
        now = market.count(b)
        for o in market.relax(b):
            assert o["count"] > now, (b, o)
