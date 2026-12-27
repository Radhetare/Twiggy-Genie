"""Restaurant search and menu routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, get_optional_current_user
from app.db.models import User
from app.schemas.commerce import MenuResponse, RestaurantResponse
from app.services.catalog import get_restaurant_menu, search_restaurants
from app.services.context_suggestions import suggest_dishes_for_context

router = APIRouter(prefix="/restaurants", tags=["restaurants"])


@router.get("", response_model=list[RestaurantResponse])
def list_restaurants(
    city: str | None = Query(default=None),
    cuisine: str | None = Query(default=None),
    query: str | None = Query(default=None),
    max_price_band: int | None = Query(default=None, ge=1, le=5),
    min_rating: float | None = Query(default=None, ge=0.0, le=5.0),
    max_eta_minutes: int | None = Query(default=None, ge=1),
    is_open: bool | None = Query(default=None),
    veg: bool | None = Query(default=None),
    respect_diet: bool = Query(default=False),
    current_user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> list[RestaurantResponse]:
    return search_restaurants(
        db,
        user=current_user,
        city=city,
        cuisine=cuisine,
        query=query,
        max_price_band=max_price_band,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        is_open=is_open,
        veg=veg,
        respect_user_diet=respect_diet,
    )


@router.get("/{restaurant_id}/menu", response_model=MenuResponse)
def get_menu(
    restaurant_id: str,
    current_user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> MenuResponse:
    return get_restaurant_menu(db, restaurant_id, user=current_user)


suggestions_router = APIRouter(tags=["suggestions"])


@suggestions_router.get("/suggestions")
def get_context_suggestions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    return suggest_dishes_for_context(db, current_user)
