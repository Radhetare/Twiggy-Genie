"""Deterministic Haversine distance and ETA helpers."""

from __future__ import annotations

import math

EARTH_RADIUS_KM = 6371.0
DEFAULT_SPEED_KMH = 22.0
DISPATCH_OVERHEAD_MINUTES = 5
DEFAULT_PREP_MINUTES = 15


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Calculate great-circle distance in kilometers between two coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(EARTH_RADIUS_KM * c, 2)


def estimate_eta_minutes(
    prep_minutes: int,
    distance_km: float,
    speed_kmh: float = DEFAULT_SPEED_KMH,
    overhead_minutes: int = DISPATCH_OVERHEAD_MINUTES,
) -> int:
    """Deterministic ETA = prep + travel time + dispatch buffer."""
    travel_minutes = (max(distance_km, 0.0) / speed_kmh) * 60.0
    return int(math.ceil(max(prep_minutes, 0) + travel_minutes + overhead_minutes))
