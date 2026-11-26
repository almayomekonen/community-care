"""MapsProvider boundary. The rest of the app never talks to a map vendor directly."""

from __future__ import annotations

import math
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings

from .http import ProviderError, request_json

GRID_DEGREES = 0.01  # ~1 km: resolution of anything location-like we ever store or show


@dataclass(frozen=True)
class GeoPoint:
    lat: float
    lng: float


def haversine_km(a: GeoPoint, b: GeoPoint) -> float:
    """Straight-line distance. This is NOT a route or travel-time estimate."""
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlat, dlng = lat2 - lat1, math.radians(b.lng - a.lng)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def snap_to_grid(point: GeoPoint) -> GeoPoint:
    """Coarsen a coordinate so an exact address can never be recovered from it."""
    return GeoPoint(round(round(point.lat / GRID_DEGREES) * GRID_DEGREES, 4), round(round(point.lng / GRID_DEGREES) * GRID_DEGREES, 4))


class MapsProvider:
    name = "none"
    #: What the browser may use to draw a map. Never contains server keys.
    def client_config(self) -> dict:
        return {"provider": "none"}

    @property
    def supports_geocoding(self) -> bool:
        return False

    #: No provider in this build offers route/ETA estimates; the UI must not claim them.
    supports_routes = False

    def geocode(self, query: str) -> GeoPoint | None:
        raise ProviderError("Address search is not configured.")


class OsmMapsProvider(MapsProvider):
    """OpenStreetMap tiles via Leaflet. No key; fine for a small pilot within OSM's tile policy."""

    name = "osm"

    def client_config(self) -> dict:
        return {"provider": "osm"}


class GoogleMapsProvider(MapsProvider):
    name = "google"
    GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"

    def __init__(self, browser_key: str, server_key: str, map_id: str = ""):
        self.browser_key, self.server_key, self.map_id = browser_key, server_key, map_id

    def client_config(self) -> dict:
        return {"provider": "google", "key": self.browser_key, "mapId": self.map_id}

    @property
    def supports_geocoding(self) -> bool:
        return bool(self.server_key)

    def geocode(self, query: str) -> GeoPoint | None:
        if not self.server_key:
            raise ProviderError("Address search is not configured.")
        params = urlencode({"address": query[:200], "region": "il", "language": "he", "key": self.server_key})
        payload = request_json("GET", f"{self.GEOCODE_URL}?{params}")
        if payload.get("status") == "ZERO_RESULTS":
            return None
        if payload.get("status") != "OK":
            raise ProviderError("Geocoding request was rejected by the provider.")
        location = payload["results"][0]["geometry"]["location"]
        # Snap immediately: the precise geocoded point is never stored or returned.
        return snap_to_grid(GeoPoint(float(location["lat"]), float(location["lng"])))


def get_maps_provider() -> MapsProvider:
    choice = settings.MAPS_PROVIDER
    if choice == "google" and settings.GOOGLE_MAPS_BROWSER_KEY:
        return GoogleMapsProvider(settings.GOOGLE_MAPS_BROWSER_KEY, settings.GOOGLE_MAPS_SERVER_KEY, settings.GOOGLE_MAPS_MAP_ID)
    if choice == "osm":
        return OsmMapsProvider()
    return MapsProvider()


def maps_status() -> dict:
    """Human-readable configuration state for the admin integrations panel."""
    choice = settings.MAPS_PROVIDER
    provider = get_maps_provider()
    problem = ""
    if choice == "google" and provider.name != "google":
        problem = "MAPS_PROVIDER=google but GOOGLE_MAPS_BROWSER_KEY is missing; using the list view."
    elif choice not in {"none", "google", "osm"}:
        problem = "Unknown MAPS_PROVIDER value; using the list view."
    return {"requested": choice, "active": provider.name, "geocoding": provider.supports_geocoding, "problem": problem}
