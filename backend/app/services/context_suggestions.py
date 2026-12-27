"""Time-of-day (IST) and live Open-Meteo weather suggestions (no API key required)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.db.models import User
from app.services import catalog as catalog_service

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
WEATHER_CACHE_TTL_SECONDS = 900.0  # 15 minutes
_weather_cache: dict[tuple[float, float], tuple[float, dict[str, Any]]] = {}

# WMO weather codes indicating rain / drizzle / thunderstorm.
_RAIN_CODES = frozenset({51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99})


def reset_weather_cache() -> None:
    _weather_cache.clear()


def get_time_bucket(now: datetime | None = None) -> str:
    ist_now = (now or datetime.now(IST)).astimezone(IST)
    hour = ist_now.hour
    if 6 <= hour < 11:
        return "breakfast"
    if 11 <= hour < 16:
        return "lunch"
    if 16 <= hour < 19:
        return "snack"
    if 19 <= hour < 23:
        return "dinner"
    return "late_night"


def _classify_condition(temp_c: float, weather_code: int) -> str:
    if weather_code in _RAIN_CODES:
        return "rainy"
    if temp_c >= 31.0:
        return "hot"
    if temp_c <= 20.0:
        return "cool"
    return "pleasant"


def fetch_weather(lat: float, lng: float) -> dict[str, Any]:
    """Fetch live weather from Open-Meteo with 15-min caching and safe offline fallback."""
    cache_key = (round(lat, 2), round(lng, 2))
    cached = _weather_cache.get(cache_key)
    if cached and (time.monotonic() - cached[0]) < WEATHER_CACHE_TTL_SECONDS:
        return cached[1]

    try:
        resp = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lng,
                "current": "temperature_2m,weather_code",
            },
            timeout=3.0,
        )
        resp.raise_for_status()
        current = resp.json().get("current") or {}
        temp_c = float(current.get("temperature_2m", 26.0))
        code = int(current.get("weather_code", 0))
        info = {
            "temp_c": round(temp_c, 1),
            "weather_code": code,
            "condition": _classify_condition(temp_c, code),
            "source": "open-meteo",
        }
    except Exception as exc:
        logger.debug("Weather fetch unavailable (%s); using fallback", type(exc).__name__)
        info = {
            "temp_c": None,
            "weather_code": None,
            "condition": "pleasant",
            "source": "fallback",
        }

    _weather_cache[cache_key] = (time.monotonic(), info)
    return info


def build_context_filters(time_bucket: str, condition: str) -> tuple[str, dict[str, Any]]:
    """Return a concise human reason plus search_dishes kwargs for time + weather."""
    if condition == "rainy":
        return "Rainy weather — warm, flavorful picks for you", {"min_spice": 2}
    if condition == "hot":
        return "Warm day — lighter, milder picks to beat the heat", {"max_spice": 2}
    if condition == "cool":
        return "Cool weather — comforting spiced picks", {"min_spice": 2}
    if time_bucket == "breakfast":
        return "Morning picks — quick & light starters", {"max_prep_minutes": 20, "max_spice": 2}
    if time_bucket == "lunch":
        return "Lunchtime favourites matching your profile", {"max_prep_minutes": 25}
    if time_bucket == "snack":
        return "Evening snack picks — quick bites", {"max_prep_minutes": 20}
    if time_bucket == "late_night":
        return "Late-night quick bites", {"max_prep_minutes": 20}
    return "Top dinner picks matching your profile", {}


def suggest_dishes_for_context(
    session: Session,
    user: User,
    *,
    now: datetime | None = None,
    limit: int = 6,
) -> dict[str, Any]:
    """Return time + weather aware dish suggestions strictly obeying user diet & allergens."""
    time_bucket = get_time_bucket(now)
    weather = fetch_weather(user.lat, user.lng)
    reason, filters = build_context_filters(time_bucket, weather["condition"])

    budget_cap = user.default_budget if user.default_budget and user.default_budget > 0 else None
    dishes = catalog_service.search_dishes(
        session,
        user=user,
        city=user.city,
        max_price=budget_cap,
        is_open=True,
        limit=limit,
        **filters,
    )
    # Fallback without spice/prep narrowing (still strictly open + diet + allergen safe).
    if not dishes:
        dishes = catalog_service.search_dishes(
            session,
            user=user,
            city=user.city,
            max_price=budget_cap,
            is_open=True,
            limit=limit,
        )

    return {
        "city": user.city,
        "time_bucket": time_bucket,
        "weather": weather,
        "reason": reason,
        "dishes": dishes,
    }
