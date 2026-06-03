"""
Outdoor destination finder – uses the Overpass API (OpenStreetMap) to find
parks, trails, beaches, and nature areas near a given location.
No API key required.
"""

from __future__ import annotations
import urllib.request
import urllib.parse
import json


def _geocode(location: str) -> tuple[float, float]:
    params = urllib.parse.urlencode({"q": location, "format": "json", "limit": 1})
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "AdventureCalendarAgent/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
    if not data:
        raise ValueError(f"Could not geocode '{location}'")
    return float(data[0]["lat"]), float(data[0]["lon"])


_ACTIVITY_TAGS: dict[str, list[str]] = {
    "hiking": [
        'node["natural"="peak"]',
        'way["highway"="path"]["sac_scale"]',
        'relation["route"="hiking"]',
    ],
    "beach": [
        'way["natural"="beach"]',
        'node["natural"="beach"]',
    ],
    "camping": [
        'node["tourism"="camp_site"]',
        'way["tourism"="camp_site"]',
    ],
    "cycling": [
        'relation["route"="bicycle"]',
        'way["highway"="cycleway"]',
    ],
    "park": [
        'way["leisure"="nature_reserve"]',
        'way["boundary"="national_park"]',
        'node["leisure"="park"]',
    ],
}

DEFAULT_TAGS = _ACTIVITY_TAGS["park"]


def find_outdoor_destination(
    near: str,
    activity_type: str = "park",
    max_results: int = 3,
) -> dict:
    """
    Find outdoor destinations near *near* matching *activity_type*.
    Returns list of places with name, type, and coordinates.
    """
    try:
        lat, lon = _geocode(near)
    except Exception as exc:
        return {"error": str(exc), "near": near}

    tags = _ACTIVITY_TAGS.get(activity_type.lower(), DEFAULT_TAGS)
    radius = 80_000  # 80 km

    # Build Overpass QL query
    union_parts = "\n".join(
        f"  {tag}(around:{radius},{lat},{lon})[\"name\"];" for tag in tags
    )
    query = f"""
[out:json][timeout:25];
(
{union_parts}
);
out body {max_results * 3};
"""

    url = "https://overpass-api.de/api/interpreter"
    data = urllib.parse.urlencode({"data": query}).encode()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "AdventureCalendarAgent/1.0"})

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
    except Exception as exc:
        return {"error": str(exc), "near": near, "activity_type": activity_type}

    places = []
    seen = set()
    for element in result.get("elements", []):
        tags_data = element.get("tags", {})
        name = tags_data.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        lat_e = element.get("lat") or (element.get("center", {}) or {}).get("lat")
        lon_e = element.get("lon") or (element.get("center", {}) or {}).get("lon")
        places.append(
            {
                "name": name,
                "type": activity_type,
                "lat": lat_e,
                "lon": lon_e,
                "description": tags_data.get("description") or tags_data.get("note") or "",
                "website": tags_data.get("website") or tags_data.get("url") or "",
            }
        )
        if len(places) >= max_results:
            break

    if not places:
        # Friendly fallback – return curated suggestions based on city
        places = _curated_fallback(near, activity_type, max_results)

    return {"near": near, "activity_type": activity_type, "destinations": places}


def _curated_fallback(near: str, activity_type: str, max_results: int) -> list[dict]:
    """Return hand-curated suggestions when the Overpass API returns nothing."""
    near_lower = near.lower()
    suggestions: list[dict] = []

    if "san diego" in near_lower or "socal" in near_lower:
        suggestions = [
            {"name": "Torrey Pines State Natural Reserve", "type": activity_type,
             "lat": 32.9274, "lon": -117.2523,
             "description": "Scenic coastal bluffs and hiking trails above the Pacific.",
             "website": "https://www.parks.ca.gov/?page_id=657"},
            {"name": "Mission Trails Regional Park", "type": activity_type,
             "lat": 32.8157, "lon": -117.0353,
             "description": "Over 60 miles of trails in the heart of San Diego.",
             "website": "https://mtrp.org"},
            {"name": "Cuyamaca Rancho State Park", "type": activity_type,
             "lat": 32.9318, "lon": -116.5799,
             "description": "Mountain hiking with oak and pine forests.",
             "website": "https://www.parks.ca.gov/?page_id=667"},
        ]
    elif "los angeles" in near_lower or "la" in near_lower:
        suggestions = [
            {"name": "Griffith Park", "type": activity_type,
             "lat": 34.1365, "lon": -118.2942,
             "description": "LA's iconic urban wilderness with observatory and trails.",
             "website": ""},
            {"name": "Malibu Creek State Park", "type": activity_type,
             "lat": 34.1086, "lon": -118.7313,
             "description": "Rolling hills and seasonal creek in the Santa Monica Mountains.",
             "website": ""},
        ]
    else:
        suggestions = [
            {"name": f"Local Park near {near}", "type": activity_type,
             "lat": None, "lon": None,
             "description": "Consider searching AllTrails or Google Maps for specific trails.",
             "website": "https://www.alltrails.com"},
        ]

    return suggestions[:max_results]
