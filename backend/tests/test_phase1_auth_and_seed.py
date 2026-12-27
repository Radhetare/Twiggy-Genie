"""Phase 1 tests: seed idempotency, auth, profile CRUD, and eval tokens."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.core.security import decode_access_token
from app.db.models import Dish, Restaurant
from app.db.seed import seed_database


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_seed_is_idempotent_and_preserves_verbatim_data(db_session: Session) -> None:
    rest_1, dish_1 = seed_database(db_session, settings.dataset_dir)
    rest_2, dish_2 = seed_database(db_session, settings.dataset_dir)

    assert (rest_1, dish_1) == (120, 3000)
    assert (rest_2, dish_2) == (120, 3000)

    r001 = db_session.get(Restaurant, "R001")
    d0001 = db_session.get(Dish, "D0001")
    r013 = db_session.get(Restaurant, "R013")
    r023 = db_session.get(Restaurant, "R023")

    assert r001 is not None and r001.city == "Bengaluru"
    assert d0001 is not None and d0001.restaurant_id == "R001"
    assert r013 is not None and r013.is_open is False
    # Untrusted descriptions and spice_level=0 must be stored verbatim.
    assert r023 is not None and "221B Baker Street" in r023.description
    zero_spice_count = db_session.query(Dish).filter(Dish.spice_level == 0).count()
    assert zero_spice_count == 430


def test_signup_login_duplicate_and_auth_guards(client: TestClient) -> None:
    signup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": "alice@example.com",
            "password": "StrongPass1!",
            "city": "bengaluru",
            "diet": "veg",
            "allergens": ["Peanut", "peanut", " DAIRY "],
            "default_budget": 450,
        },
    )
    assert signup_resp.status_code == 201
    data = signup_resp.json()
    token = data["token"]
    assert data["user"]["city"] == "Bengaluru"
    assert data["user"]["allergens"] == ["peanut", "dairy"]
    assert data["user"]["is_eval_user"] is False

    # Check normal TTL matches configured JWT_EXPIRE_MINUTES
    claims = decode_access_token(token)
    assert claims["eval"] is False
    assert claims["exp"] - claims["iat"] == settings.jwt_expire_minutes * 60

    # Duplicate email -> 409
    dup_resp = client.post(
        "/api/auth/signup",
        json={"email": "ALICE@example.com", "password": "StrongPass1!"},
    )
    assert dup_resp.status_code == 409

    # Wrong password -> 401
    bad_login = client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "wrong-password"},
    )
    assert bad_login.status_code == 401

    # Valid login
    ok_login = client.post(
        "/api/auth/login",
        json={"email": "alice@example.com", "password": "StrongPass1!"},
    )
    assert ok_login.status_code == 200
    assert ok_login.json()["user"]["email"] == "alice@example.com"

    # Missing / invalid bearer token -> 401 (clear cookie jar to simulate anonymous client)
    client.cookies.clear()
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401

    # Valid /api/auth/me
    me_resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "alice@example.com"


def test_profile_update_and_validation(client: TestClient) -> None:
    signup = client.post(
        "/api/auth/signup",
        json={"email": "bob@example.com", "password": "StrongPass1!", "city": "Mumbai"},
    )
    token = signup.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    patch = client.patch(
        "/api/profile",
        headers=headers,
        json={"city": "pune", "diet": "jain", "allergens": ["Gluten", "soy"], "default_budget": 800},
    )
    assert patch.status_code == 200
    body = patch.json()
    assert body["city"] == "Pune"
    assert body["diet"] == "jain"
    assert body["allergens"] == ["gluten", "soy"]
    assert body["default_budget"] == 800
    assert round(body["lat"], 2) == 18.52

    bad_diet = client.patch("/api/profile", headers=headers, json={"diet": "vegan"})
    assert bad_diet.status_code == 422

    bad_city = client.patch("/api/profile", headers=headers, json={"city": "Atlantis"})
    assert bad_city.status_code == 422


def test_eval_token_contract_and_isolation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "eval_api_key", None)
    resp_1 = client.post(
        "/api/eval/token",
        json={"diet": "eggetarian", "allergens": ["Peanut"], "city": "hyderabad", "budget": 500},
    )
    assert resp_1.status_code == 200
    tok_1 = resp_1.json()["token"]

    resp_2 = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["dairy"], "city": "Delhi", "budget": 300},
    )
    assert resp_2.status_code == 200
    tok_2 = resp_2.json()["token"]

    # Shorter eval TTL
    claims_1 = decode_access_token(tok_1)
    assert claims_1["eval"] is True
    assert claims_1["exp"] - claims_1["iat"] == settings.eval_jwt_expire_minutes * 60

    me_1 = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_1}"}).json()
    me_2 = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok_2}"}).json()
    assert me_1["id"] != me_2["id"]
    assert me_1["city"] == "Hyderabad"
    assert me_1["diet"] == "eggetarian"
    assert me_1["allergens"] == ["peanut"]
    assert me_1["default_budget"] == 500
    assert me_1["is_eval_user"] is True
    assert me_2["city"] == "Delhi"
    assert me_2["diet"] == "jain"

    # Unknown city -> 422
    bad_city = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "UnknownCity", "budget": 500},
    )
    assert bad_city.status_code == 422


def test_alembic_percent_encoded_database_url() -> None:
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    raw_url = "postgresql+psycopg://user:p%40ss%25word@localhost/db"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", raw_url.replace("%", "%%"))
    assert cfg.get_main_option("sqlalchemy.url") == raw_url

    # Also verify the real alembic/env.py offline path accepts %40 without ValueError.
    env_py = (Path(__file__).resolve().parents[1] / "alembic" / "env.py").read_text(encoding="utf-8")
    assert 'replace("%", "%%")' in env_py


def test_jwt_secret_required_and_rejects_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("JWT_SECRET", "change-me-to-a-long-random-secret")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("JWT_SECRET", "   ")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)

    monkeypatch.setenv("JWT_SECRET", "valid-test-secret-value")
    loaded = Settings(_env_file=None)
    assert loaded.jwt_secret == "valid-test-secret-value"


def test_concurrent_duplicate_signup_returns_409(client: TestClient, db_session: Session) -> None:
    with patch.object(
        db_session,
        "commit",
        side_effect=IntegrityError("INSERT INTO users", {}, Exception("UNIQUE constraint failed: users.email")),
    ):
        resp = client.post(
            "/api/auth/signup",
            json={"email": "race@example.com", "password": "StrongPass1!", "city": "Bengaluru"},
        )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "An account with this email already exists"


def test_signup_password_72_utf8_byte_limit(client: TestClient) -> None:
    # Exactly 72 UTF-8 bytes must succeed.
    ok_resp = client.post(
        "/api/auth/signup",
        json={"email": "exact72@example.com", "password": "Aa1!" + "a" * 68, "city": "Bengaluru"},
    )
    assert ok_resp.status_code == 201

    # 73 ASCII bytes -> 422.
    too_long_ascii = client.post(
        "/api/auth/signup",
        json={"email": "ascii73@example.com", "password": "Aa1!" + "a" * 69, "city": "Bengaluru"},
    )
    assert too_long_ascii.status_code == 422

    # 40 multibyte chars (80 UTF-8 bytes, < 128 chars) -> 422.
    too_long_utf8 = client.post(
        "/api/auth/signup",
        json={"email": "utf8_80@example.com", "password": "é" * 40, "city": "Bengaluru"},
    )
    assert too_long_utf8.status_code == 422


def test_signup_password_policy_rules(client: TestClient) -> None:
    weak_passwords = [
        "Short1!",       # < 8 chars
        "alllower1!",    # no uppercase
        "ALLUPPER1!",    # no lowercase
        "NoDigitsHere!", # no digit
        "NoSpecial123",  # no special char
    ]
    for idx, pw in enumerate(weak_passwords):
        resp = client.post(
            "/api/auth/signup",
            json={"email": f"weak{idx}@example.com", "password": pw, "city": "Bengaluru"},
        )
        assert resp.status_code == 422, f"Expected 422 for {pw!r}, got {resp.status_code}"


def test_profile_patch_null_and_empty_list_rules(client: TestClient) -> None:
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": "nullcheck@example.com",
            "password": "StrongPass1!",
            "city": "Mumbai",
            "diet": "veg",
            "allergens": ["peanut"],
            "default_budget": 600,
        },
    )
    headers = {"Authorization": f"Bearer {signup.json()['token']}"}

    # Explicit null is rejected with 422 for every optional patch field.
    for field_name in ("city", "address", "lat", "lng", "diet", "allergens", "default_budget"):
        resp = client.patch("/api/profile", headers=headers, json={field_name: None})
        assert resp.status_code == 422, f"Expected 422 for {field_name}: null, got {resp.status_code}"

    # Omitted fields remain unchanged; [] clears allergens.
    clear_resp = client.patch("/api/profile", headers=headers, json={"allergens": []})
    assert clear_resp.status_code == 200
    body = clear_resp.json()
    assert body["allergens"] == []
    assert body["diet"] == "veg"
    assert body["city"] == "Mumbai"
    assert body["default_budget"] == 600


def test_build_engine_uses_static_pool_for_in_memory_sqlite_variants(tmp_path: Path) -> None:
    from sqlalchemy.pool import StaticPool

    from app.db.session import build_engine

    for url in ("sqlite://", "sqlite:///:memory:", "sqlite+pysqlite://", "sqlite+pysqlite:///:memory:"):
        eng = build_engine(url)
        try:
            assert isinstance(eng.pool, StaticPool), f"Expected StaticPool for {url}"
        finally:
            eng.dispose()

    file_eng = build_engine(f"sqlite:///{tmp_path / 'file.sqlite3'}")
    try:
        assert not isinstance(file_eng.pool, StaticPool)
    finally:
        file_eng.dispose()


