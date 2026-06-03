"""
Weather tool – uses the free Open-Meteo API (no API key required).
Falls back to a stub when the network is unavailable (handy for unit tests).
"""

from __future__ import annotations
import datetime
import urllib.request
import urllib.parse
import json


# Simple geocoder using Nominatim (OSM) – also free
def _geocode(location: str) -> tuple[float, float]:
    """Return (lat, lon) for a location string."""
    params = urllib.parse.urlencode({"q": location, "format": "json", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "AdventureCalendarAgent/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    if not data:
        raise ValueError(f"Could not geocode '{location}'")
    return float(data[0]["lat"]), float(data[0]["lon"])


def get_weather(location: str, date: str | None = None) -> dict:
    """
    Fetch weather forecast for *location* on *date* (ISO YYYY-MM-DD).
    Returns a dict with temperature_c, precipitation_mm, condition, wind_kph.
    """
    if date is None:
        date = datetime.date.today().isoformat()

    try:
        lat, lon = _geocode(location)
    except Exception:
        # Fallback: try parsing as "lat,lon"
        try:
            lat_s, lon_s = location.split(",")
            lat, lon = float(lat_s), float(lon_s)
        except ValueError:
            return {
                "error": f"Could not geocode location: {location}",
                "location": location,
                "date": date,
            }

    params = urllib.parse.urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,weathercode,windspeed_10m_max",
            "timezone": "auto",
            "start_date": date,
            "end_date": date,
        }
    )
    url = f"https://api.open-meteo.com/v1/forecast?{params}"

    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        return {"error": str(exc), "location": location, "date": date}

    daily = data.get("daily", {})
    if not daily.get("time"):
        return {"error": "No forecast data returned", "location": location, "date": date}

    code = (daily.get("weathercode") or [0])[0]
    condition = _wmo_to_condition(code)
    temp_max = (daily.get("temperature_2m_max") or [None])[0]
    temp_min = (daily.get("temperature_2m_min") or [None])[0]
    precip = (daily.get("precipitation_sum") or [0.0])[0]
    wind = (daily.get("windspeed_10m_max") or [0.0])[0]

    return {
        "location": location,
        "date": date,
        "temperature_max_c": temp_max,
        "temperature_min_c": temp_min,
        "temperature_max_f": round(temp_max * 9 / 5 + 32, 1) if temp_max is not None else None,
        "temperature_min_f": round(temp_min * 9 / 5 + 32, 1) if temp_min is not None else None,
        "precipitation_mm": precip,
        "condition": condition,
        "wind_kph": wind,
        "outdoor_rating": _outdoor_rating(code, precip, wind),
    }


# ── Helpers ────────────────────────────────────────────────────────────────────

def _wmo_to_condition(code: int) -> str:
    mapping = {
        0: "Clear sky",
        1: "Mainly clear",
        2: "Partly cloudy",
        3: "Overcast",
        45: "Foggy",
        48: "Depositing rime fog",
        51: "Light drizzle",
        53: "Moderate drizzle",
        55: "Dense drizzle",
        61: "Slight rain",
        63: "Moderate rain",
        65: "Heavy rain",
        71: "Slight snow",
        73: "Moderate snow",
        75: "Heavy snow",
        80: "Slight showers",
        81: "Moderate showers",
        82: "Violent showers",
        95: "Thunderstorm",
        96: "Thunderstorm with slight hail",
        99: "Thunderstorm with heavy hail",
    }
    return mapping.get(code, f"Unknown (code {code})")


def _outdoor_rating(code: int, precip_mm: float, wind_kph: float) -> str:
    if code >= 95:
        return "Poor – thunderstorms expected"
    if code >= 61 or precip_mm > 10:
        return "Fair – rain expected, bring gear"
    if wind_kph > 50:
        return "Fair – very windy"
    if code <= 3:
        return "Excellent"
    return "Good"
