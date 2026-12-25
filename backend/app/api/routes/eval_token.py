"""Open endpoint creating isolated eval users and returning bearer tokens."""

from __future__ import annotations

import secrets
from uuid import uuid4

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.constants import CITY_CENTROIDS
from app.core.security import create_access_token, hash_password
from app.db.models import User
from app.schemas.auth import EvalTokenRequest, EvalTokenResponse

router = APIRouter(prefix="/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenResponse)
def issue_eval_token(
    payload: EvalTokenRequest,
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    default_lat, default_lng = CITY_CENTROIDS[payload.city]
    user = User(
        email=f"eval-{uuid4().hex}@eval.local",
        password_hash=hash_password(secrets.token_urlsafe(24)),
        city=payload.city,
        address=f"{payload.city} Center",
        lat=default_lat,
        lng=default_lng,
        diet=payload.diet,
        allergens=payload.allergens,
        default_budget=payload.budget,
        is_eval_user=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, is_eval_user=True)
    return EvalTokenResponse(token=token)
