"""Thin REST client for the Google Places API (New)."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests

from leadgen import storage

TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACE_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"

# nextPageToken must be listed, or Google leaves it out and paging stops at page 1.
TEXT_SEARCH_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.location,"
    "nextPageToken"
)
# Same billing tier as TEXT_SEARCH_FIELD_MASK (types and location are Pro).
LOCATE_AREA_FIELD_MASK = "places.displayName,places.location,places.types"
PLACE_DETAILS_FIELD_MASK = (
    "id,displayName,formattedAddress,nationalPhoneNumber,websiteUri,"
    "businessStatus,rating,userRatingCount,types,primaryType"
)

EARTH_RADIUS_METERS = 6_371_000
MAX_TEXT_SEARCH_PAGES = 3
RETRY_ATTEMPTS = 3
RETRY_BASE_DELAY_SECONDS = 1.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class PlacesAPIError(RuntimeError):
    """Raised when the Places API returns a non-retryable error."""


@dataclass
class ApiCallCounter:
    """Simple mutable counter for tracking API calls made during a run."""

    count: int = 0

    def increment(self) -> None:
        self.count += 1


def _get_api_key() -> str:
    api_key = os.environ.get("GOOGLE_PLACES_API_KEY")
    if not api_key:
        raise PlacesAPIError(
            "GOOGLE_PLACES_API_KEY environment variable is not set. "
            "Copy .env.example to .env and fill in your key."
        )
    return api_key


def _request_with_retry(
    method: str,
    url: str,
    headers: Dict[str, str],
    json_body: Optional[Dict[str, Any]] = None,
    counter: Optional[ApiCallCounter] = None,
    endpoint: Optional[str] = None,
) -> Dict[str, Any]:
    last_exception: Optional[Exception] = None

    for attempt in range(RETRY_ATTEMPTS):
        if counter is not None:
            counter.increment()
        try:
            response = requests.request(
                method, url, headers=headers, json=json_body, timeout=30
            )
        except requests.RequestException as exc:
            last_exception = exc
            time.sleep(RETRY_BASE_DELAY_SECONDS * (2**attempt))
            continue

        if endpoint is not None:
            storage.log_api_call(endpoint)

        if response.status_code in RETRYABLE_STATUS_CODES:
            last_exception = PlacesAPIError(
                f"Places API returned {response.status_code}: {response.text}"
            )
            time.sleep(RETRY_BASE_DELAY_SECONDS * (2**attempt))
            continue

        if not response.ok:
            raise PlacesAPIError(
                f"Places API returned {response.status_code}: {response.text}"
            )

        return response.json()

    raise PlacesAPIError(
        f"Places API request failed after {RETRY_ATTEMPTS} attempts: {last_exception}"
    )


@dataclass(frozen=True)
class Area:
    """A sub-area as Google located it."""

    name: str
    latitude: float
    longitude: float


def locate_area(query: str, counter: Optional[ApiCallCounter] = None) -> Optional[Area]:
    """Find the centre of a named locality, or None if Google has no match.

    Prefers real localities over roads, and roads over businesses that just
    happen to have the area in their name.
    """
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": _get_api_key(),
        "X-Goog-FieldMask": LOCATE_AREA_FIELD_MASK,
    }
    data = _request_with_retry(
        "POST",
        TEXT_SEARCH_URL,
        headers,
        {"textQuery": query, "pageSize": 5},
        counter,
        endpoint="text_search",
    )

    def rank(place: Dict[str, Any]) -> int:
        types = place.get("types", [])
        return 0 if "political" in types else 1 if "route" in types else 2

    places = sorted((p for p in data.get("places", []) if p.get("location")), key=rank)
    if not places:
        return None
    best = places[0]
    return Area(
        name=best.get("displayName", {}).get("text", ""),
        latitude=best["location"]["latitude"],
        longitude=best["location"]["longitude"],
    )


def bounding_box(area: Area, radius_meters: float) -> Dict[str, Any]:
    """locationRestriction enclosing the circle (Text Search only takes rectangles)."""
    d_lat = math.degrees(radius_meters / EARTH_RADIUS_METERS)
    d_lng = d_lat / math.cos(math.radians(area.latitude))
    return {
        "rectangle": {
            "low": {"latitude": area.latitude - d_lat, "longitude": area.longitude - d_lng},
            "high": {"latitude": area.latitude + d_lat, "longitude": area.longitude + d_lng},
        }
    }


def within_radius(
    location: Optional[Dict[str, float]], area: Area, radius_meters: float
) -> bool:
    """True if location is inside the circle. A place without coordinates is kept."""
    if not location:
        return True
    lat1, lat2 = math.radians(area.latitude), math.radians(location["latitude"])
    d_lng = math.radians(location["longitude"] - area.longitude)
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * math.asin(math.sqrt(h)) <= radius_meters


def text_search(
    query: str,
    location_restriction: Optional[Dict[str, Any]] = None,
    counter: Optional[ApiCallCounter] = None,
) -> List[Dict[str, Any]]:
    """Run a Text Search (New) query, paginating up to MAX_TEXT_SEARCH_PAGES pages.

    Returns a list of dicts with keys: place_id, name, address, location.
    """
    api_key = _get_api_key()
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": TEXT_SEARCH_FIELD_MASK,
    }

    body: Dict[str, Any] = {"textQuery": query}
    if location_restriction is not None:
        body["locationRestriction"] = location_restriction

    results: List[Dict[str, Any]] = []
    page_token: Optional[str] = None

    for _ in range(MAX_TEXT_SEARCH_PAGES):
        page_body = dict(body)
        if page_token:
            page_body["pageToken"] = page_token

        data = _request_with_retry(
            "POST", TEXT_SEARCH_URL, headers, page_body, counter, endpoint="text_search"
        )

        for place in data.get("places", []):
            results.append(
                {
                    "place_id": place.get("id"),
                    "name": place.get("displayName", {}).get("text"),
                    "address": place.get("formattedAddress"),
                    "location": place.get("location"),
                }
            )

        page_token = data.get("nextPageToken")
        if not page_token:
            break

        # nextPageToken needs a short delay before it becomes valid.
        time.sleep(2)

    return results


def get_place_details(
    place_id: str, counter: Optional[ApiCallCounter] = None
) -> Dict[str, Any]:
    """Fetch Place Details (New) for a single place_id."""
    api_key = _get_api_key()
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": PLACE_DETAILS_FIELD_MASK,
    }
    url = PLACE_DETAILS_URL.format(place_id=place_id)

    data = _request_with_retry(
        "GET", url, headers, counter=counter, endpoint="get_place_details"
    )

    return {
        "place_id": data.get("id"),
        "name": data.get("displayName", {}).get("text"),
        "address": data.get("formattedAddress"),
        "phone": data.get("nationalPhoneNumber"),
        "website": data.get("websiteUri"),
        "business_status": data.get("businessStatus"),
        "rating": data.get("rating"),
        "rating_count": data.get("userRatingCount"),
        "types": data.get("types"),
        "primary_type": data.get("primaryType"),
    }
