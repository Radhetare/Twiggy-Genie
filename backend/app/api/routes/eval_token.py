"""Open endpoint creating isolated eval users and returning bearer tokens."""

from __future__ import annotations

import hmac
import secrets
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import settings
from app.core.constants import CITY_CENTROIDS
from app.core.rate_limit import check_rate_limit
from app.core.security import create_access_token, hash_password
from app.db.models import User
from app.schemas.auth import EvalTokenRequest, EvalTokenResponse

router = APIRouter(prefix="/eval", tags=["eval"])


@router.post("/token", response_model=EvalTokenResponse)
def issue_eval_token(
    request: Request,
    payload: EvalTokenRequest,
    x_eval_api_key: str | None = Header(default=None, alias="X-Eval-Api-Key"),
    db: Session = Depends(get_db),
) -> EvalTokenResponse:
    check_rate_limit(request, scope="eval_token", limit=15, window_seconds=60.0)
    expected_key = (settings.eval_api_key or "").strip()
    if expected_key:
        if not x_eval_api_key or not hmac.compare_digest(x_eval_api_key.strip(), expected_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid X-Eval-Api-Key",
            )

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
