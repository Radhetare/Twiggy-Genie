"""Password hashing (bcrypt) and stateless JWT helpers."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import bcrypt
import jwt

from app.core.config import settings

# In-memory server-side session tracker: jti -> last_seen monotonic timestamp.
_session_last_seen: dict[str, float] = {}
_revoked_jtis: set[str] = set()


def _prune_sessions(max_idle: float) -> None:
    now = time.monotonic()
    expired = [jti for jti, ts in _session_last_seen.items() if now - ts >= max_idle]
    for jti in expired:
        _session_last_seen.pop(jti, None)


def reset_session_tracker() -> None:
    _session_last_seen.clear()
    _revoked_jtis.clear()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(
    user_id: str,
    *,
    is_eval_user: bool = False,
    expire_minutes: int | None = None,
) -> str:
    ttl_minutes = (
        expire_minutes
        if expire_minutes is not None
        else (settings.eval_jwt_expire_minutes if is_eval_user else settings.jwt_expire_minutes)
    )
    now = datetime.now(timezone.utc)
    jti = uuid4().hex
    payload: dict[str, Any] = {
        "sub": user_id,
        "jti": jti,
        "eval": is_eval_user,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
    }
    if not is_eval_user:
        _session_last_seen[jti] = time.monotonic()
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def revoke_token(token: str) -> None:
    try:
        payload = decode_access_token(token)
        jti = payload.get("jti")
        if isinstance(jti, str):
            _revoked_jtis.add(jti)
            _session_last_seen.pop(jti, None)
    except jwt.PyJWTError:
        pass


def touch_session_and_check_idle(payload: dict[str, Any]) -> None:
    """Enforce server-side revocation and inactivity timeout for non-eval user JWTs."""
    jti = payload.get("jti")
    if not isinstance(jti, str):
        return
    if jti in _revoked_jtis:
        raise jwt.InvalidTokenError("Token has been revoked")
    if payload.get("eval"):
        return

    idle_limit = float(settings.session_idle_seconds)
    if idle_limit <= 0:
        return

    _prune_sessions(idle_limit * 2)
    now = time.monotonic()
    last_seen = _session_last_seen.get(jti)
    if last_seen is not None and (now - last_seen) >= idle_limit:
        _session_last_seen.pop(jti, None)
        _revoked_jtis.add(jti)
        raise jwt.ExpiredSignatureError("Session expired due to inactivity")
    _session_last_seen[jti] = now


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
