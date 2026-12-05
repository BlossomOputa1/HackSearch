"""Deterministic lightweight geocoder mapping event locations to `[lat, lon]` globe pins."""

from __future__ import annotations

import hashlib

from src.models import Event

# Known African & international city/country centroids: keyword -> (lat, lon, short_place)
PLACE_COORDS: tuple[tuple[str, float, float, str], ...] = (
    ("lagos", 6.5244, 3.3792, "Lagos, NG"),
    ("abuja", 9.0765, 7.3986, "Abuja, NG"),
    ("port harcourt", 4.8156, 7.0498, "Port Harcourt, NG"),
    ("ibadan", 7.3775, 3.9470, "Ibadan, NG"),
    ("enugu", 6.4584, 7.5464, "Enugu, NG"),
    ("kano", 12.0022, 8.5920, "Kano, NG"),
    ("nigeria", 9.0820, 8.6753, "Nigeria"),
    ("nairobi", -1.2921, 36.8219, "Nairobi, KE"),
    ("kenya", -0.0236, 37.9062, "Kenya"),
    ("accra", 5.6037, -0.1870, "Accra, GH"),
    ("ghana", 7.9465, -1.0232, "Ghana"),
    ("kigali", -1.9441, 30.0619, "Kigali, RW"),
    ("rwanda", -1.9403, 29.8739, "Rwanda"),
    ("cape town", -33.9249, 18.4241, "Cape Town, ZA"),
    ("johannesburg", -26.2041, 28.0473, "Johannesburg, ZA"),
    ("south africa", -28.4793, 24.6727, "South Africa"),
    ("cairo", 30.0444, 31.2357, "Cairo, EG"),
    ("egypt", 26.8206, 30.8025, "Egypt"),
    ("tunis", 36.8065, 10.1815, "Tunis, TN"),
    ("tunisia", 33.8869, 9.5375, "Tunisia"),
    ("algiers", 36.7538, 3.0588, "Algiers, DZ"),
    ("algeria", 28.0339, 1.6596, "Algeria"),
    ("casablanca", 33.5731, -7.5898, "Casablanca, MA"),
    ("morocco", 31.7917, -7.0926, "Morocco"),
    ("dakar", 14.7167, -17.4677, "Dakar, SN"),
    ("senegal", 14.4974, -14.4524, "Senegal"),
    ("addis ababa", 9.0320, 38.7469, "Addis Ababa, ET"),
    ("ethiopia", 9.1450, 40.4897, "Ethiopia"),
    ("kampala", 0.3476, 32.5825, "Kampala, UG"),
    ("uganda", 1.3733, 32.2903, "Uganda"),
    ("dar es salaam", -6.7924, 39.2083, "Dar es Salaam, TZ"),
    ("tanzania", -6.3690, 34.8888, "Tanzania"),
    ("abidjan", 5.3600, -4.0083, "Abidjan, CI"),
    ("benin", 6.3703, 2.3912, "Cotonou, BJ"),
    ("cameroon", 3.8480, 11.5021, "Cameroon"),
    ("zambia", -15.3875, 28.3228, "Lusaka, ZM"),
    ("zimbabwe", -17.8252, 31.0335, "Harare, ZW"),
    ("namibia", -22.5609, 17.0658, "Windhoek, NA"),
    ("botswana", -24.6282, 25.9231, "Gaborone, BW"),
)

# Pan-African hubs used when an event is tagged "Africa (Online)" without a specific country
AFRICA_HUBS: tuple[tuple[float, float, str], ...] = (
    (6.5244, 3.3792, "Lagos · Africa Online"),
    (-1.2921, 36.8219, "Nairobi · Africa Online"),
    (5.6037, -0.1870, "Accra · Africa Online"),
    (-26.2041, 28.0473, "Johannesburg · Africa Online"),
    (30.0444, 31.2357, "Cairo · Africa Online"),
    (-1.9441, 30.0619, "Kigali · Africa Online"),
    (14.7167, -17.4677, "Dakar · Africa Online"),
    (9.0320, 38.7469, "Addis Ababa · Africa Online"),
)

# Global tech hubs used to distribute "Global (Online)" events visually across the world globe
GLOBAL_ONLINE_HUBS: tuple[tuple[float, float, str], ...] = (
    (6.5244, 3.3792, "Global Online · West Africa Node"),
    (51.5074, -0.1278, "Global Online · Europe Node"),
    (37.7749, -122.4194, "Global Online · Americas West"),
    (40.7128, -74.0060, "Global Online · Americas East"),
    (52.5200, 13.4050, "Global Online · Central Europe"),
    (12.9716, 77.5946, "Global Online · South Asia"),
    (1.3521, 103.8198, "Global Online · SE Asia"),
    (35.6762, 139.6503, "Global Online · East Asia"),
    (-23.5505, -46.6333, "Global Online · LATAM Node"),
    (43.6532, -79.3832, "Global Online · North America"),
    (-1.2921, 36.8219, "Global Online · East Africa Node"),
    (-33.8688, 151.2093, "Global Online · Oceania Node"),
)


def _stable_slot(seed: str, modulo: int) -> int:
    digest = hashlib.sha1(seed.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % modulo


def _jitter(seed: str) -> tuple[float, float]:
    """Tiny deterministic offset (+-1.4 deg) so multiple pins in the same city don't overlap."""
    digest = hashlib.sha1((seed + ":jitter").encode("utf-8")).digest()
    dlat = ((digest[0] / 255.0) - 0.5) * 2.6
    dlon = ((digest[1] / 255.0) - 0.5) * 2.6
    return round(dlat, 2), round(dlon, 2)


def resolve_event_coords(ev: Event) -> tuple[float, float, str]:
    """Return `(lat, lon, pin_label)` for an Event so every listing appears on the 3D globe."""
    hay = f"{ev.location} {ev.name}".lower()
    dlat, dlon = _jitter(ev.id)

    for keyword, lat, lon, label in PLACE_COORDS:
        if keyword in hay:
            suffix = " (Online)" if ev.format == "online" and "online" not in label.lower() else ""
            return round(lat + dlat * 0.45, 2), round(lon + dlon * 0.45, 2), f"{label}{suffix}"

    if ev.region in {"nigeria", "africa"}:
        lat, lon, label = AFRICA_HUBS[_stable_slot(ev.id, len(AFRICA_HUBS))]
        return round(lat + dlat, 2), round(lon + dlon, 2), label

    lat, lon, label = GLOBAL_ONLINE_HUBS[_stable_slot(ev.id, len(GLOBAL_ONLINE_HUBS))]
    return round(lat + dlat, 2), round(lon + dlon, 2), label
