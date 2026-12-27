"""Authentication routes: signup, login, and current user."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import AUTH_COOKIE_NAME, bearer_scheme, get_current_user, get_db
from app.core.config import settings
from app.core.constants import CITY_CENTROIDS
from app.core.rate_limit import check_rate_limit
from app.core.security import create_access_token, hash_password, revoke_token, verify_password
from app.db.models import User
from app.schemas.auth import AuthResponse, LoginRequest, ProfileResponse, SignupRequest

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.jwt_expire_minutes * 60,
        path="/",
    )


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(
    request: Request,
    response: Response,
    payload: SignupRequest,
    db: Session = Depends(get_db),
) -> AuthResponse:
    check_rate_limit(request, scope="auth_signup", limit=30, window_seconds=60.0)
    email = payload.email.lower()
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    default_lat, default_lng = CITY_CENTROIDS[payload.city]
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        city=payload.city,
        address=payload.address or f"{payload.city} Center",
        lat=payload.lat if payload.lat is not None else default_lat,
        lng=payload.lng if payload.lng is not None else default_lng,
        diet=payload.diet,
        allergens=payload.allergens,
        default_budget=payload.default_budget,
        is_eval_user=False,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from exc
    db.refresh(user)

    token = create_access_token(user.id, is_eval_user=False)
    _set_auth_cookie(response, token)
    return AuthResponse(token=token, user=ProfileResponse.model_validate(user))


@router.post("/login", response_model=AuthResponse)
def login(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> AuthResponse:
    check_rate_limit(request, scope="auth_login", limit=10, window_seconds=60.0)
    email = payload.email.lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token = create_access_token(user.id, is_eval_user=user.is_eval_user)
    _set_auth_cookie(response, token)
    return AuthResponse(token=token, user=ProfileResponse.model_validate(user))


@router.get("/me", response_model=ProfileResponse)
def me(current_user: User = Depends(get_current_user)) -> ProfileResponse:
    return ProfileResponse.model_validate(current_user)


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, bool]:
    if credentials is not None and credentials.scheme.lower() == "bearer":
        revoke_token(credentials.credentials)
    cookie_token = request.cookies.get(AUTH_COOKIE_NAME)
    if cookie_token:
        revoke_token(cookie_token)
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"logged_out": True}
