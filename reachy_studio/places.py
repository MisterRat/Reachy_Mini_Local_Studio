"""Find a place by country and postal code or town, for the weather (Open-Meteo's place search).

Nobody knows their coordinates: Studio looks them up once, when the user presses
the button, and keeps only the place picked. The search is Open-Meteo's (GeoNames
data): it knows the postal codes of many countries, not of all, and of the UK only
the first part ("SW1A"). A town name works everywhere.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx

WEATHER_URL = "https://api.open-meteo.com"
GEOCODING_URL = os.environ.get("REACHY_STUDIO_GEOCODING_URL") or "https://geocoding-api.open-meteo.com"
MAX_RESULTS = 10


class PlaceError(Exception):
    """The lookup failed; the message is meant for the user."""


def attempts(country: str, query: str) -> list[str]:
    """The spellings to try, best first: as typed, then the shorter postal code some countries are listed by."""
    q = " ".join(query.split())
    out = [q]
    if any(c.isdigit() for c in q):
        compact = re.sub(r"[\s-]", "", q).upper()
        if country == "GB" and re.fullmatch(r"[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}", compact):
            out.append(compact[:-3])  # SW1A 1AA -> SW1A
        elif country == "CA" and re.fullmatch(r"[A-Z]\d[A-Z]\d[A-Z]\d", compact):
            out.append(compact[:3])
        elif country == "NL" and re.fullmatch(r"\d{4}[A-Z]{2}", compact):
            out.append(compact[:4])
        elif country == "US" and re.fullmatch(r"\d{9}", compact):
            out.append(compact[:5])  # ZIP+4
        out.append(compact)
    return list(dict.fromkeys(out))


def _place(hit: dict[str, Any]) -> dict[str, Any] | None:
    try:
        lat, lon = float(hit["latitude"]), float(hit["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    name = str(hit.get("name") or "").strip()
    region = str(hit.get("admin1") or "").strip()
    country = str(hit.get("country") or "").strip()
    parts = [p for p in dict.fromkeys((name, region, country)) if p]
    return {"name": name, "label": ", ".join(parts), "location": f"{lat:.4f},{lon:.4f}"}


def search(country: str, query: str, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Places in *country* (two-letter code) for a postal code or town: [{"name", "label", "location"}]."""
    country = country.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise PlaceError("Choose a country first.")
    query = query.strip()[:80]
    if len(query) < 2:
        raise PlaceError("Type a postal code or a town.")
    own = client is None
    client = client or httpx.Client(timeout=10, follow_redirects=True)
    try:
        for text in attempts(country, query):
            r = client.get(f"{GEOCODING_URL}/v1/search", params={
                "name": text, "count": MAX_RESULTS, "countryCode": country, "format": "json"})
            r.raise_for_status()
            found: dict[str, dict[str, Any]] = {}
            for hit in r.json().get("results") or []:
                place = _place(hit) if isinstance(hit, dict) else None
                if place:
                    found.setdefault(place["label"], place)
            if found:
                return list(found.values())
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        raise PlaceError("Couldn't reach Open-Meteo to look that up. Is this computer online?") from e
    finally:
        if own:
            client.close()
    return []
