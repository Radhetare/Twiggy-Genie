"""Shared domain constants."""

DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")

CITY_CENTROIDS: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9716, 77.5946),
    "Chennai": (13.0827, 80.2707),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Mumbai": (19.0760, 72.8777),
    "Pune": (18.5204, 73.8567),
}

CITY_LOOKUP: dict[str, str] = {city.lower(): city for city in CITY_CENTROIDS}

ORDER_LIFECYCLE: tuple[str, ...] = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)

ORDER_STATUSES: tuple[str, ...] = (*ORDER_LIFECYCLE, "CANCELLED")
CANCELLABLE_STATUSES: frozenset[str] = frozenset({"PLACED", "ACCEPTED", "PREPARING"})


def normalize_city(city: str) -> str:
    """Validate and canonicalize city name case-insensitively."""
    key = city.strip().lower()
    canonical = CITY_LOOKUP.get(key)
    if canonical is None:
        supported = ", ".join(sorted(CITY_CENTROIDS))
        raise ValueError(f"Unsupported city '{city}'. Supported cities: {supported}")
    return canonical


def normalize_allergens(allergens: list[str] | None) -> list[str]:
    """Lowercase, trim, and deduplicate allergen names while preserving order."""
    if not allergens:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in allergens:
        cleaned = item.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result
