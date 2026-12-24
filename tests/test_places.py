"""Weather place lookup: country + postal code or town, through Open-Meteo's place search."""

import httpx
import pytest

from reachy_studio import places

HIT = {"name": "Beverly Hills", "latitude": 34.07362, "longitude": -118.40036, "admin1": "California",
       "country": "United States"}


def client(answers, seen):
    def handle(request):
        q = dict(request.url.params)
        seen.append((q["countryCode"], q["name"]))
        return httpx.Response(200, json={"results": answers[q["name"]]} if q["name"] in answers else {})
    return httpx.Client(transport=httpx.MockTransport(handle))


def test_postal_code_gives_a_place_to_confirm():
    seen = []
    assert places.search("us", " 90210 ", client({"90210": [HIT, HIT]}, seen)) == [
        {"name": "Beverly Hills", "label": "Beverly Hills, California, United States", "location": "34.0736,-118.4004"}]
    assert seen == [("US", "90210")]


@pytest.mark.parametrize("country, typed, listed", [
    ("GB", "SW1A 1AA", "SW1A"), ("GB", "m11ae", "M1"), ("CA", "K1A 0B6", "K1A"), ("NL", "1012 AB", "1012"),
    ("US", "90210-1234", "90210"), ("PL", "00-001", "00001")])
def test_full_codes_fall_back_to_the_part_that_is_listed(country, typed, listed):
    seen = []
    assert places.search(country, typed, client({listed: [HIT]}, seen))
    assert seen[0] == (country, typed) and seen[-1] == (country, listed)


def test_town_is_asked_once_and_unknown_is_empty():
    seen = []
    assert places.search("AU", "Sydney", client({}, seen)) == [] and seen == [("AU", "Sydney")]


def test_mistakes_and_no_internet_are_explained():
    with pytest.raises(places.PlaceError, match="country"):
        places.search("", "90210")
    with pytest.raises(places.PlaceError, match="postal code"):
        places.search("US", " ")

    def down(request):
        raise httpx.ConnectError("no network")
    with pytest.raises(places.PlaceError, match="online"):
        places.search("US", "90210", httpx.Client(transport=httpx.MockTransport(down)))


def test_endpoint(local, monkeypatch):
    monkeypatch.setattr(places, "search", lambda c, q: [{"name": c, "label": q, "location": "1,2"}])
    assert local.get("/api/places", params={"country": "FR", "q": "75001"}).json()["places"][0]["label"] == "75001"
    monkeypatch.undo()
    assert local.get("/api/places", params={"country": "", "q": "75001"}).status_code == 400
