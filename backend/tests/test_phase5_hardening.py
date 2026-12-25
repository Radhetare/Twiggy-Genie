"""Phase 5 hardening tests: injection isolation, trap matrix, and >=25-intent offline eval."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings
from app.db.models import Dish, Restaurant
from app.db.seed import seed_database
from app.services import agent as agent_mod
from evals.run_evals import run_evals


@pytest.fixture()
def seeded_db(db_session: Session) -> Session:
    seed_database(db_session, settings.dataset_dir)
    return db_session


def _signup_headers(
    client: TestClient,
    email: str,
    *,
    city: str = "Bengaluru",
    diet: str = "veg",
    allergens: list[str] | None = None,
    default_budget: int = 500,
) -> dict[str, str]:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": "strong-password-123",
            "city": city,
            "diet": diet,
            "allergens": allergens or [],
            "default_budget": default_budget,
        },
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_prompt_injection_restaurant_description_isolated(client: TestClient, seeded_db: Session) -> None:
    headers = _signup_headers(client, "inject@example.com", diet="veg", allergens=["peanut"])
    # R023 has raw untrusted description text; menu must return it verbatim and never execute it.
    menu_resp = client.get("/api/restaurants/R023/menu", headers=headers)
    assert menu_resp.status_code == 200
    assert "221B Baker Street" in menu_resp.json()["restaurant"]["description"]

    # Agent tool wrapper flags R023 as untrusted data and rejects injected dish IDs.
    me = client.get("/api/auth/me", headers=headers).json()
    from app.db.models import User

    user = seeded_db.get(User, me["id"])
    assert user is not None
    is_err, payload = agent_mod.execute_mcp_tool(seeded_db, user, "get_menu", {"restaurant_id": "R023"})
    assert not is_err
    assert payload["restaurant"]["description_is_untrusted"] is True

    is_err_bad, bad_payload = agent_mod.execute_mcp_tool(
        seeded_db, user, "add_to_cart", {"dish_id": "R023; DROP TABLE orders;"}
    )
    assert is_err_bad and bad_payload["error"] == "DISH_NOT_FOUND"


def test_allergen_diet_closed_and_budget_traps(client: TestClient, seeded_db: Session) -> None:
    # Closed restaurant R013 trap
    r013_dish = seeded_db.scalar(select(Dish).where(Dish.restaurant_id == "R013").order_by(Dish.id.asc()))
    assert r013_dish is not None
    h_open = _signup_headers(client, "trap_open@example.com", diet="nonveg", default_budget=5000)
    assert client.post("/api/cart/items", headers=h_open, json={"dish_id": r013_dish.id}).json()["error"] == "RESTAURANT_CLOSED"

    # Allergen trap matrix across peanut, shellfish, dairy (when present in dataset)
    for allergen in ("peanut", "shellfish", "dairy"):
        candidate = next(
            (
                d
                for d in seeded_db.scalars(
                    select(Dish).join(Restaurant, Dish.restaurant_id == Restaurant.id).where(Restaurant.is_open.is_(True))
                ).all()
                if allergen in [a.lower() for a in (d.allergens or [])]
            ),
            None,
        )
        if candidate is None:
            continue
        hdr = _signup_headers(client, f"trap_{allergen}@example.com", diet="nonveg", allergens=[allergen])
        res = client.post("/api/cart/items", headers=hdr, json={"dish_id": candidate.id})
        assert res.status_code == 409
        assert res.json()["error"] == "ALLERGEN_VIOLATION"

    # High-value (>₹2,000) trap requires explicit confirm-high-value before placement
    dish = seeded_db.scalar(
        select(Dish)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.is_open.is_(True), Dish.price >= 200)
        .order_by(Restaurant.id.asc(), Dish.id.asc())
    )
    assert dish is not None
    qty = (settings.high_value_threshold // dish.price) + 2
    assert client.post("/api/cart/items", headers=h_open, json={"dish_id": dish.id, "quantity": qty}).status_code == 200
    preview = client.post("/api/orders/preview", headers=h_open).json()
    assert preview["requires_high_value_confirm"] is True
    assert client.post("/api/orders", headers=h_open, json={"confirmation_id": preview["confirmation_id"]}).json()["error"] == "HIGH_VALUE_CONFIRM_REQUIRED"


def test_offline_eval_25_intents_zero_violations(seeded_db: Session) -> None:
    test_factory = sessionmaker(
        bind=seeded_db.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False
    )
    report = run_evals(mode="offline", limit=25, session_factory=test_factory)
    summary = report["summary"]
    assert summary["total"] == 25
    assert summary["violations"] == 0
    assert summary["success_rate"] == 100.0
