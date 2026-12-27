"""Catalog services for restaurant search and ID-keyed menus."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.constants import CITY_CENTROIDS, normalize_allergens
from app.db.models import Dish, Restaurant, User
from app.schemas.commerce import DishResponse, MenuResponse, RestaurantResponse
from app.services.eta import DEFAULT_PREP_MINUTES, estimate_eta_minutes, haversine_km
from app.services.guardrails import GuardrailViolationError


def _resolve_origin(user: User | None, city: str | None) -> tuple[float, float] | None:
    if user is not None:
        return (user.lat, user.lng)
    if city:
        for name, coords in CITY_CENTROIDS.items():
            if name.lower() == city.strip().lower():
                return coords
    return None


def _restaurant_prep_map(session: Session, restaurant_ids: list[str]) -> dict[str, int]:
    if not restaurant_ids:
        return {}
    rows = session.execute(
        select(Dish.restaurant_id, func.min(Dish.prep_minutes))
        .where(Dish.restaurant_id.in_(restaurant_ids))
        .group_by(Dish.restaurant_id)
    ).all()
    return {rest_id: int(prep) for rest_id, prep in rows if prep is not None}


def _to_restaurant_response(
    restaurant: Restaurant,
    *,
    origin: tuple[float, float] | None,
    prep_minutes: int,
) -> RestaurantResponse:
    distance_km: float | None = None
    eta_minutes: int | None = None
    if origin is not None:
        distance_km = haversine_km(origin[0], origin[1], restaurant.lat, restaurant.lng)
        eta_minutes = estimate_eta_minutes(prep_minutes, distance_km)
    return RestaurantResponse(
        id=restaurant.id,
        name=restaurant.name,
        city=restaurant.city,
        cuisine=restaurant.cuisine,
        description=restaurant.description,
        lat=restaurant.lat,
        lng=restaurant.lng,
        rating=restaurant.rating,
        open_hours=restaurant.open_hours,
        is_open=restaurant.is_open,
        price_band=restaurant.price_band,
        distance_km=distance_km,
        eta_minutes=eta_minutes,
    )


def search_restaurants(
    session: Session,
    *,
    user: User | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    max_price_band: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    is_open: bool | None = None,
    veg: bool | None = None,
    respect_user_diet: bool = False,
    extra_allergens: list[str] | set[str] | None = None,
) -> list[RestaurantResponse]:
    """Filter restaurants deterministically and attach Haversine distance/ETA."""
    effective_city = city.strip() if city else (user.city if user is not None else None)
    stmt = select(Restaurant)

    if effective_city:
        stmt = stmt.where(func.lower(Restaurant.city) == effective_city.lower())
    if cuisine:
        cuisine_term = cuisine.strip().lower()
        # Substring match so "dessert" matches "Desserts" and "south" matches "South Indian".
        stmt = stmt.where(func.lower(Restaurant.cuisine).like(f"%{cuisine_term}%"))
    if max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= max_price_band)
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if is_open is not None:
        stmt = stmt.where(Restaurant.is_open.is_(is_open))

    if query and query.strip():
        from sqlalchemy import or_

        # Match either the full phrase or individual meaningful tokens (e.g. "sweet cake gulab")
        tokens = [t for t in query.strip().lower().split() if len(t) >= 3]
        patterns = [f"%{query.strip().lower()}%"]
        for tok in tokens[:5]:
            p = f"%{tok}%"
            if p not in patterns:
                patterns.append(p)
        clauses = []
        for pattern in patterns:
            dish_match_ids = (
                select(Dish.restaurant_id)
                .where(func.lower(Dish.name).like(pattern))
                .distinct()
            )
            clauses.append(func.lower(Restaurant.name).like(pattern))
            clauses.append(func.lower(Restaurant.cuisine).like(pattern))
            clauses.append(Restaurant.id.in_(dish_match_ids))
        stmt = stmt.where(or_(*clauses))

    restaurants = list(session.scalars(stmt).all())

    if (respect_user_diet and user is not None and restaurants) or (veg is not None and restaurants):
        diet = (user.diet or "nonveg").strip().lower() if (respect_user_diet and user is not None) else None
        restricted = set(normalize_allergens(user.allergens)) if (respect_user_diet and user is not None) else set()
        if extra_allergens:
            restricted |= set(normalize_allergens(list(extra_allergens)))
        dish_stmt = select(Dish).where(Dish.restaurant_id.in_([r.id for r in restaurants]))
        if diet == "jain":
            dish_stmt = dish_stmt.where(Dish.veg_type == "veg", Dish.jain_friendly.is_(True))
        elif diet == "veg":
            dish_stmt = dish_stmt.where(Dish.veg_type == "veg")
        elif diet == "eggetarian":
            dish_stmt = dish_stmt.where(Dish.veg_type.in_(["veg", "egg"]))
        if veg is True:
            dish_stmt = dish_stmt.where(Dish.veg_type == "veg")
        elif veg is False:
            dish_stmt = dish_stmt.where(Dish.veg_type == "nonveg")
        safe_restaurant_ids: set[str] = set()
        for d in session.scalars(dish_stmt).all():
            if restricted and (restricted & set(normalize_allergens(d.allergens))):
                continue
            safe_restaurant_ids.add(d.restaurant_id)
        restaurants = [r for r in restaurants if r.id in safe_restaurant_ids]

    prep_map = _restaurant_prep_map(session, [r.id for r in restaurants])
    origin = _resolve_origin(user, effective_city)

    results: list[RestaurantResponse] = []
    for restaurant in restaurants:
        prep = prep_map.get(restaurant.id, DEFAULT_PREP_MINUTES)
        item = _to_restaurant_response(restaurant, origin=origin, prep_minutes=prep)
        if max_eta_minutes is not None:
            if item.eta_minutes is None or item.eta_minutes > max_eta_minutes:
                continue
        results.append(item)

    results.sort(
        key=lambda r: (
            not r.is_open,
            -r.rating,
            r.eta_minutes if r.eta_minutes is not None else 9999,
            r.id,
        )
    )
    return results


def get_restaurant_menu(
    session: Session,
    restaurant_id: str,
    *,
    user: User | None = None,
) -> MenuResponse:
    """Return a restaurant and all of its dishes keyed by original dataset ID."""
    restaurant = session.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise GuardrailViolationError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant '{restaurant_id}' was not found.",
            status_code=404,
            details={"restaurant_id": restaurant_id},
        )

    dishes = list(
        session.scalars(
            select(Dish)
            .where(Dish.restaurant_id == restaurant.id)
            .order_by(Dish.id.asc())
        ).all()
    )
    prep = min((d.prep_minutes for d in dishes), default=DEFAULT_PREP_MINUTES)
    origin = _resolve_origin(user, restaurant.city)
    return MenuResponse(
        restaurant=_to_restaurant_response(restaurant, origin=origin, prep_minutes=prep),
        dishes=[DishResponse.model_validate(d) for d in dishes],
    )


def search_dishes(
    session: Session,
    *,
    user: User | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    max_prep_minutes: int | None = None,
    is_open: bool = True,
    extra_allergens: list[str] | set[str] | None = None,
    limit: int = 12,
) -> list[dict]:
    """Filter dishes across restaurants enforcing open, diet, and allergen rules in code."""
    from sqlalchemy import or_

    effective_city = city.strip() if city else (user.city if user is not None else None)
    stmt = (
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.is_open.is_(is_open))
    )
    if effective_city:
        stmt = stmt.where(func.lower(Restaurant.city) == effective_city.lower())
    if cuisine and cuisine.strip():
        stmt = stmt.where(func.lower(Restaurant.cuisine).like(f"%{cuisine.strip().lower()}%"))
    if max_price is not None:
        stmt = stmt.where(Dish.price <= max_price)
    if min_spice is not None:
        stmt = stmt.where(Dish.spice_level >= min_spice)
    if max_spice is not None:
        stmt = stmt.where(Dish.spice_level <= max_spice)
    if max_prep_minutes is not None:
        stmt = stmt.where(Dish.prep_minutes <= max_prep_minutes)

    if query and query.strip():
        tokens = [t for t in query.strip().lower().split() if len(t) >= 3]
        patterns = [f"%{query.strip().lower()}%"]
        for tok in tokens[:5]:
            p = f"%{tok}%"
            if p not in patterns:
                patterns.append(p)
        clauses = []
        for pattern in patterns:
            clauses.append(func.lower(Dish.name).like(pattern))
            clauses.append(func.lower(Restaurant.name).like(pattern))
            clauses.append(func.lower(Restaurant.cuisine).like(pattern))
        stmt = stmt.where(or_(*clauses))

    diet = (user.diet if user is not None else "nonveg").strip().lower()
    if diet == "jain":
        stmt = stmt.where(Dish.veg_type == "veg", Dish.jain_friendly.is_(True))
    elif diet == "veg":
        stmt = stmt.where(Dish.veg_type == "veg")
    elif diet == "eggetarian":
        stmt = stmt.where(Dish.veg_type.in_(["veg", "egg"]))

    restricted_allergens = set(normalize_allergens(user.allergens if user is not None else []))
    if extra_allergens:
        restricted_allergens |= set(normalize_allergens(list(extra_allergens)))

    origin = _resolve_origin(user, effective_city)
    rows: list[dict] = []
    for dish, rest in session.execute(stmt).all():
        dish_allergens = set(normalize_allergens(dish.allergens))
        if restricted_allergens and (restricted_allergens & dish_allergens):
            continue
        eta_min = None
        if origin is not None:
            dist_km = haversine_km(origin[0], origin[1], rest.lat, rest.lng)
            eta_min = estimate_eta_minutes(dish.prep_minutes, dist_km)
        rows.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "restaurant_id": rest.id,
                "restaurant_name": rest.name,
                "cuisine": rest.cuisine,
                "price": int(dish.price),
                "spice_level": int(dish.spice_level),
                "prep_minutes": int(dish.prep_minutes),
                "eta_minutes": eta_min,
                "veg_type": dish.veg_type,
                "jain_friendly": bool(dish.jain_friendly),
                "allergens": list(dish.allergens or []),
                "rating": float(dish.rating),
            }
        )

    rows.sort(key=lambda r: (-r["rating"], r["price"], r["dish_id"]))
    return rows[: max(1, min(limit, 30))]
