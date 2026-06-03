"""
Drive-time estimator using the OSRM public API (free, no key required).
Falls back to straight-line estimation when OSRM is unreachable.
"""

from __future__ import annotations
import urllib.request
import urllib.parse
import json
import math


def _geocode(location: str) -> tuple[float, float]:
    params = urllib.parse.urlencode({"q": location, "format": "json", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "AdventureCalendarAgent/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    if not data:
        raise ValueError(f"Could not geocode '{location}'")
    return float(data[0]["lat"]), float(data[0]["lon"])


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def estimate_drive_time(origin: str, destination: str) -> dict:
    """
    Estimate driving distance (km/miles) and time (minutes) between two places.
    """
    try:
        olat, olon = _geocode(origin)
        dlat, dlon = _geocode(destination)
    except Exception as exc:
        return {"error": str(exc), "origin": origin, "destination": destination}

    # Try OSRM
    try:
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{olon},{olat};{dlon},{dlat}?overview=false"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "AdventureCalendarAgent/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())

        if data.get("code") == "Ok" and data.get("routes"):
            route = data["routes"][0]
            distance_m = route["distance"]
            duration_s = route["duration"]
            distance_km = round(distance_m / 1000, 1)
            distance_mi = round(distance_km * 0.621371, 1)
            duration_min = round(duration_s / 60)
            return {
                "origin": origin,
                "destination": destination,
                "distance_km": distance_km,
                "distance_miles": distance_mi,
                "duration_minutes": duration_min,
                "duration_human": _format_duration(duration_min),
                "source": "OSRM",
            }
    except Exception:
        pass  # Fall through to straight-line estimate

    # Straight-line fallback (multiply by 1.3 road factor)
    km = _haversine_km(olat, olon, dlat, dlon)
    road_km = round(km * 1.3, 1)
    road_mi = round(road_km * 0.621371, 1)
    # Assume 80 km/h average
    duration_min = round(road_km / 80 * 60)
    return {
        "origin": origin,
        "destination": destination,
        "distance_km": road_km,
        "distance_miles": road_mi,
        "duration_minutes": duration_min,
        "duration_human": _format_duration(duration_min),
        "source": "estimate (straight-line × 1.3)",
    }


def _format_duration(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    if h == 0:
        return f"{m} min"
    return f"{h}h {m}min"
