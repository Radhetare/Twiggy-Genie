"""Authenticated user profile routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.core.constants import CITY_CENTROIDS
from app.db.models import User
from app.schemas.auth import ProfileResponse, ProfileUpdateRequest

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("", response_model=ProfileResponse)
def get_profile(current_user: User = Depends(get_current_user)) -> ProfileResponse:
    return ProfileResponse.model_validate(current_user)


@router.patch("", response_model=ProfileResponse)
def update_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    city_changed = payload.city is not None and payload.city != current_user.city
    if payload.city is not None:
        current_user.city = payload.city
    if payload.address is not None:
        current_user.address = payload.address
    if payload.lat is not None:
        current_user.lat = payload.lat
    elif city_changed:
        current_user.lat = CITY_CENTROIDS[current_user.city][0]
    if payload.lng is not None:
        current_user.lng = payload.lng
    elif city_changed:
        current_user.lng = CITY_CENTROIDS[current_user.city][1]
    if payload.diet is not None:
        current_user.diet = payload.diet
    if payload.allergens is not None:
        current_user.allergens = payload.allergens
    if payload.default_budget is not None:
        current_user.default_budget = payload.default_budget

    db.add(current_user)
    db.commit()
    db.refresh(current_user)
    return ProfileResponse.model_validate(current_user)
