"""Phase 2 tests: Commerce API, deterministic ETA, guardrails, confirmations, and order simulator."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Dish, Order, OrderConfirmation, Restaurant
from app.db.seed import seed_database


@pytest.fixture()
def seeded_db(db_session: Session) -> Session:
    seed_database(db_session, settings.dataset_dir)
    return db_session


def _signup_headers(
    client: TestClient,
    email: str,
    *,
    city: str = "Bengaluru",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    default_budget: int = 500,
) -> dict[str, str]:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": "StrongPass1!",
            "city": city,
            "diet": diet,
            "allergens": allergens or [],
            "default_budget": default_budget,
        },
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def _find_open_restaurant_and_dish(
    db: Session,
    *,
    exclude_restaurant_id: str | None = None,
    veg_type: str | None = None,
    jain_friendly: bool | None = None,
    has_allergen: bool | None = None,
    min_price: int | None = None,
) -> tuple[Restaurant, Dish]:
    stmt = (
        select(Restaurant, Dish)
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.is_open.is_(True))
        .order_by(Restaurant.id.asc(), Dish.id.asc())
    )
    if exclude_restaurant_id is not None:
        stmt = stmt.where(Restaurant.id != exclude_restaurant_id)
    if veg_type is not None:
        stmt = stmt.where(Dish.veg_type == veg_type)
    if jain_friendly is not None:
        stmt = stmt.where(Dish.jain_friendly.is_(jain_friendly))
    if min_price is not None:
        stmt = stmt.where(Dish.price >= min_price)

    for rest, dish in db.execute(stmt).all():
        allergens = list(dish.allergens or [])
        if has_allergen is True and not allergens:
            continue
        if has_allergen is False and allergens:
            continue
        return rest, dish
    raise AssertionError("No matching open restaurant/dish found in seed dataset")


def test_restaurant_search_defaults_filters_and_eta(client: TestClient, seeded_db: Session) -> None:
    headers = _signup_headers(client, "searcher@example.com", city="Bengaluru")

    # Defaults to user's city and includes closed restaurant R013 unless is_open=true.
    r013 = seeded_db.get(Restaurant, "R013")
    assert r013 is not None and r013.is_open is False

    all_city = client.get("/api/restaurants", headers=headers)
    assert all_city.status_code == 200
    rows = all_city.json()
    assert rows
    assert all(r["city"] == "Bengaluru" for r in rows)
    assert all(r["distance_km"] is not None and r["eta_minutes"] is not None for r in rows)

    only_open = client.get("/api/restaurants", headers=headers, params={"is_open": "true"})
    assert only_open.status_code == 200
    assert all(r["is_open"] is True for r in only_open.json())

    # Closed restaurant R013 appears when searching its own city unfiltered.
    r013_city = client.get("/api/restaurants", params={"city": r013.city})
    assert r013_city.status_code == 200
    assert any(r["id"] == "R013" for r in r013_city.json())

    r013_open_only = client.get("/api/restaurants", params={"city": r013.city, "is_open": "true"})
    assert r013_open_only.status_code == 200
    assert all(r["id"] != "R013" for r in r013_open_only.json())

    # Filters: min_rating, max_price_band, max_eta_minutes
    filtered = client.get(
        "/api/restaurants",
        headers=headers,
        params={"min_rating": 4.0, "max_price_band": 3, "max_eta_minutes": 120},
    )
    assert filtered.status_code == 200
    for row in filtered.json():
        assert row["rating"] >= 4.0
        assert row["price_band"] <= 3
        assert row["eta_minutes"] <= 120


def test_menu_endpoint_preserves_ids(client: TestClient, seeded_db: Session) -> None:
    menu_resp = client.get("/api/restaurants/R001/menu")
    assert menu_resp.status_code == 200
    body = menu_resp.json()
    assert body["restaurant"]["id"] == "R001"
    assert len(body["dishes"]) > 0
    ids = [d["id"] for d in body["dishes"]]
    assert len(ids) == len(set(ids))

    missing = client.get("/api/restaurants/R999/menu")
    assert missing.status_code == 404
    assert missing.json()["error"] == "RESTAURANT_NOT_FOUND"


def test_closed_restaurant_allergen_and_diet_hard_gates(client: TestClient, seeded_db: Session) -> None:
    # Closed restaurant R013 blocked.
    closed_dish = seeded_db.scalar(select(Dish).where(Dish.restaurant_id == "R013").order_by(Dish.id.asc()))
    assert closed_dish is not None
    open_user = _signup_headers(client, "closedcheck@example.com", diet="nonveg")
    closed_resp = client.post("/api/cart/items", headers=open_user, json={"dish_id": closed_dish.id, "quantity": 1})
    assert closed_resp.status_code == 409
    assert closed_resp.json()["error"] == "RESTAURANT_CLOSED"

    # Allergen blocked.
    _, allergic_dish = _find_open_restaurant_and_dish(seeded_db, has_allergen=True)
    target_allergen = allergic_dish.allergens[0]
    allergic_user = _signup_headers(client, "allergy@example.com", diet="nonveg", allergens=[target_allergen])
    allergy_resp = client.post("/api/cart/items", headers=allergic_user, json={"dish_id": allergic_dish.id})
    assert allergy_resp.status_code == 409
    assert allergy_resp.json()["error"] == "ALLERGEN_VIOLATION"

    # Diet violations: veg, jain, eggetarian.
    _, nonveg_dish = _find_open_restaurant_and_dish(seeded_db, veg_type="nonveg")
    veg_user = _signup_headers(client, "veg@example.com", diet="veg")
    assert client.post("/api/cart/items", headers=veg_user, json={"dish_id": nonveg_dish.id}).json()["error"] == "DIET_VIOLATION"

    egg_user = _signup_headers(client, "egg@example.com", diet="eggetarian")
    assert client.post("/api/cart/items", headers=egg_user, json={"dish_id": nonveg_dish.id}).json()["error"] == "DIET_VIOLATION"

    _, non_jain_veg = _find_open_restaurant_and_dish(seeded_db, veg_type="veg", jain_friendly=False)
    jain_user = _signup_headers(client, "jain@example.com", diet="jain")
    assert client.post("/api/cart/items", headers=jain_user, json={"dish_id": non_jain_veg.id}).json()["error"] == "DIET_VIOLATION"


def test_cart_crud_single_restaurant_and_versioning(client: TestClient, seeded_db: Session) -> None:
    rest1, dish1 = _find_open_restaurant_and_dish(seeded_db, has_allergen=False)
    rest2, dish2 = _find_open_restaurant_and_dish(seeded_db, exclude_restaurant_id=rest1.id, has_allergen=False)
    headers = _signup_headers(client, "cart@example.com", diet="nonveg")

    empty = client.get("/api/cart", headers=headers).json()
    assert empty["item_count"] == 0
    v0 = empty["version"]

    # Add item
    added = client.post("/api/cart/items", headers=headers, json={"dish_id": dish1.id, "quantity": 2}).json()
    assert added["restaurant_id"] == rest1.id
    assert added["item_count"] == 2
    assert added["version"] > v0

    # Adding from different restaurant -> 409 unless clear_existing=true
    conflict = client.post("/api/cart/items", headers=headers, json={"dish_id": dish2.id, "quantity": 1})
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "DIFFERENT_RESTAURANT"

    switched = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish2.id, "quantity": 1, "clear_existing": True},
    )
    assert switched.status_code == 200
    assert switched.json()["restaurant_id"] == rest2.id
    assert switched.json()["item_count"] == 1

    # Update quantity
    updated = client.patch(f"/api/cart/items/{dish2.id}", headers=headers, json={"quantity": 3}).json()
    assert updated["item_count"] == 3

    # Remove item
    removed = client.delete(f"/api/cart/items/{dish2.id}", headers=headers).json()
    assert removed["item_count"] == 0
    assert removed["restaurant_id"] is None

    # Clear cart endpoint
    client.post("/api/cart/items", headers=headers, json={"dish_id": dish1.id, "quantity": 1})
    cleared = client.delete("/api/cart", headers=headers).json()
    assert cleared["item_count"] == 0


def test_confirmation_invalidation_budget_warning_and_high_value_gate(
    client: TestClient, seeded_db: Session
) -> None:
    _, cheap_dish = _find_open_restaurant_and_dish(seeded_db, has_allergen=False, min_price=200)
    headers = _signup_headers(client, "orders@example.com", diet="nonveg", default_budget=100)

    # 1. Add item exceeding default_budget (soft warning, still allowed to place).
    client.post("/api/cart/items", headers=headers, json={"dish_id": cheap_dish.id, "quantity": 1})
    preview = client.post("/api/orders/preview", headers=headers)
    assert preview.status_code == 200
    pdata = preview.json()
    assert any(w["code"] == "BUDGET_EXCEEDED" for w in pdata["warnings"])

    # Invalid confirmation ID -> 404
    bad = client.post("/api/orders", headers=headers, json={"confirmation_id": "does-not-exist"})
    assert bad.status_code == 404
    assert bad.json()["error"] == "INVALID_CONFIRMATION"

    # Mutating cart invalidates confirmation -> 409 STALE_CONFIRMATION
    client.patch(f"/api/cart/items/{cheap_dish.id}", headers=headers, json={"quantity": 2})
    stale = client.post("/api/orders", headers=headers, json={"confirmation_id": pdata["confirmation_id"]})
    assert stale.status_code == 409
    assert stale.json()["error"] == "STALE_CONFIRMATION"

    # Expired confirmation -> 409 CONFIRMATION_EXPIRED
    fresh_preview = client.post("/api/orders/preview", headers=headers).json()
    conf = seeded_db.get(OrderConfirmation, fresh_preview["confirmation_id"])
    assert conf is not None
    conf.expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
    seeded_db.commit()
    expired = client.post("/api/orders", headers=headers, json={"confirmation_id": fresh_preview["confirmation_id"]})
    assert expired.status_code == 409
    assert expired.json()["error"] == "CONFIRMATION_EXPIRED"

    # 2. High-value order (> ₹2,000) requires confirm-high-value first.
    qty_high = (settings.high_value_threshold // cheap_dish.price) + 2
    client.patch(f"/api/cart/items/{cheap_dish.id}", headers=headers, json={"quantity": qty_high})
    hv_preview = client.post("/api/orders/preview", headers=headers).json()
    assert hv_preview["subtotal"] > settings.high_value_threshold
    assert hv_preview["requires_high_value_confirm"] is True
    assert any(w["code"] == "HIGH_VALUE_ORDER" for w in hv_preview["warnings"])

    blocked = client.post("/api/orders", headers=headers, json={"confirmation_id": hv_preview["confirmation_id"]})
    assert blocked.status_code == 409
    assert blocked.json()["error"] == "HIGH_VALUE_CONFIRM_REQUIRED"

    confirmed = client.post(
        "/api/orders/confirm-high-value",
        headers=headers,
        json={"confirmation_id": hv_preview["confirmation_id"]},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["high_value_confirmed"] is True

    placed = client.post("/api/orders", headers=headers, json={"confirmation_id": hv_preview["confirmation_id"]})
    assert placed.status_code == 201
    assert placed.json()["status"] == "PLACED"

    # Reusing the same confirmation ID fails -> 409 CONFIRMATION_ALREADY_USED
    client.post("/api/cart/items", headers=headers, json={"dish_id": cheap_dish.id, "quantity": 1})
    reused = client.post("/api/orders", headers=headers, json={"confirmation_id": hv_preview["confirmation_id"]})
    assert reused.status_code == 409
    assert reused.json()["error"] == "CONFIRMATION_ALREADY_USED"


def test_order_simulator_cancel_boundary_and_user_isolation(
    client: TestClient, seeded_db: Session
) -> None:
    _, dish = _find_open_restaurant_and_dish(seeded_db, has_allergen=False)
    user_a = _signup_headers(client, "usera@example.com", diet="nonveg", default_budget=5000)
    user_b = _signup_headers(client, "userb@example.com", diet="nonveg", default_budget=5000)

    # Order 1: advance through PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
    client.post("/api/cart/items", headers=user_a, json={"dish_id": dish.id, "quantity": 1})
    p1 = client.post("/api/orders/preview", headers=user_a).json()
    o1 = client.post("/api/orders", headers=user_a, json={"confirmation_id": p1["confirmation_id"]}).json()
    order_id = o1["id"]

    # User B cannot access/advance/cancel User A's order
    assert client.get(f"/api/orders/{order_id}", headers=user_b).status_code == 404
    assert client.post(f"/api/orders/{order_id}/advance", headers=user_b).status_code == 404
    assert client.post(f"/api/orders/{order_id}/cancel", headers=user_b).status_code == 404

    assert client.post(f"/api/orders/{order_id}/advance", headers=user_a).json()["status"] == "ACCEPTED"
    assert client.post(f"/api/orders/{order_id}/advance", headers=user_a).json()["status"] == "PREPARING"
    assert client.post(f"/api/orders/{order_id}/advance", headers=user_a).json()["status"] == "OUT_FOR_DELIVERY"

    # Cancellation blocked at OUT_FOR_DELIVERY
    cant_cancel = client.post(f"/api/orders/{order_id}/cancel", headers=user_a)
    assert cant_cancel.status_code == 409
    assert cant_cancel.json()["error"] == "ORDER_NOT_CANCELLABLE"

    assert client.post(f"/api/orders/{order_id}/advance", headers=user_a).json()["status"] == "DELIVERED"

    # Order 2: test time-based auto-advance on read and valid cancellation before OUT_FOR_DELIVERY
    client.post("/api/cart/items", headers=user_a, json={"dish_id": dish.id, "quantity": 1})
    p2 = client.post("/api/orders/preview", headers=user_a).json()
    o2 = client.post("/api/orders", headers=user_a, json={"confirmation_id": p2["confirmation_id"]}).json()

    db_order = seeded_db.get(Order, o2["id"])
    assert db_order is not None
    db_order.status_updated_at = datetime.now(timezone.utc) - timedelta(seconds=35)
    seeded_db.commit()

    fetched = client.get(f"/api/orders/{o2['id']}", headers=user_a).json()
    assert fetched["status"] == "ACCEPTED"

    cancelled = client.post(f"/api/orders/{o2['id']}/cancel", headers=user_a)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"


def test_coderabbit_review_regression_fixes(client: TestClient, seeded_db: Session) -> None:
    from sqlalchemy import text

    # 1. Optional auth rejects non-Bearer Authorization header with 401
    non_bearer = client.get("/api/restaurants", headers={"Authorization": "Basic dTpw"})
    assert non_bearer.status_code == 401

    # 2. Auth schema bounds: address > 255, budget > int32 max, non-finite coords -> 422
    assert (
        client.post(
            "/api/auth/signup",
            json={"email": "longaddr@example.com", "password": "StrongPass1!", "address": "x" * 256},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/signup",
            json={"email": "bigbudget@example.com", "password": "StrongPass1!", "default_budget": 2_147_483_648},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 2_147_483_648},
        ).status_code
        == 422
    )
    headers = _signup_headers(client, "coords@example.com", diet="nonveg")
    assert (
        client.patch(
            "/api/profile",
            headers={**headers, "Content-Type": "application/json"},
            content='{"lat": Infinity}',
        ).status_code
        == 422
    )
    assert (
        client.patch("/api/profile", headers=headers, json={"address": "a" * 256}).status_code == 422
    )
    assert (
        client.patch("/api/profile", headers=headers, json={"default_budget": 2_147_483_648}).status_code == 422
    )

    # 3. Diet change before positive quantity increase is blocked, removal still allowed
    _, nonveg_dish = _find_open_restaurant_and_dish(seeded_db, veg_type="nonveg", has_allergen=False)
    assert client.post("/api/cart/items", headers=headers, json={"dish_id": nonveg_dish.id, "quantity": 1}).status_code == 200
    assert client.patch("/api/profile", headers=headers, json={"diet": "veg"}).status_code == 200
    inc = client.patch(f"/api/cart/items/{nonveg_dish.id}", headers=headers, json={"quantity": 2})
    assert inc.status_code == 409
    assert inc.json()["error"] == "DIET_VIOLATION"
    assert client.patch(f"/api/cart/items/{nonveg_dish.id}", headers=headers, json={"quantity": 0}).status_code == 200

    # 4. Auto-advance preserves 30s boundary so polling at second 59 still reaches PREPARING at second 60
    assert client.patch("/api/profile", headers=headers, json={"diet": "nonveg"}).status_code == 200
    _, dish = _find_open_restaurant_and_dish(seeded_db, has_allergen=False)
    client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})
    p = client.post("/api/orders/preview", headers=headers).json()
    o = client.post("/api/orders", headers=headers, json={"confirmation_id": p["confirmation_id"]}).json()

    db_order = seeded_db.get(Order, o["id"])
    assert db_order is not None
    # Simulate reading at t=59s (1 step done, 29s remainder preserved)
    db_order.status_updated_at = datetime.now(timezone.utc) - timedelta(seconds=59)
    seeded_db.commit()
    at_59 = client.get(f"/api/orders/{o['id']}", headers=headers).json()
    assert at_59["status"] == "ACCEPTED"
    # Backdate boundary by 1s (simulating 1 more second elapsed -> t=60s)
    seeded_db.expire_all()
    db_order = seeded_db.get(Order, o["id"])
    assert db_order is not None
    db_order.status_updated_at = db_order.status_updated_at - timedelta(seconds=1)
    seeded_db.commit()
    at_60 = client.get(f"/api/orders/{o['id']}", headers=headers).json()
    assert at_60["status"] == "PREPARING"

    # 5. SQLite foreign_keys pragma is ON in test engine
    fk_enabled = seeded_db.execute(text("PRAGMA foreign_keys")).scalar()
    assert fk_enabled == 1


def test_veg_false_filter_and_atomic_swap_cart_item(client: TestClient, seeded_db: Session) -> None:
    from app.db.models import User
    from app.services import cart as cart_service
    from app.services.guardrails import GuardrailViolationError

    # ?veg=false returns only restaurants that have at least one nonveg dish
    nv_rests = client.get("/api/restaurants", params={"city": "Bengaluru", "is_open": "true", "veg": "false"}).json()
    assert len(nv_rests) > 0
    for r in nv_rests:
        nv_count = seeded_db.query(Dish).filter(Dish.restaurant_id == r["id"], Dish.veg_type == "nonveg").count()
        assert nv_count > 0

    # Atomic swap keeps old item intact when replacement dish violates diet guardrail
    hdrs = _signup_headers(client, "swapper@example.com", diet="veg")
    me = client.get("/api/auth/me", headers=hdrs).json()
    user = seeded_db.get(User, me["id"])
    assert user is not None
    rest, veg_dish = _find_open_restaurant_and_dish(seeded_db, veg_type="veg", has_allergen=False)
    _, nv_dish = _find_open_restaurant_and_dish(seeded_db, veg_type="nonveg")
    cart_service.add_to_cart(seeded_db, user, dish_id=veg_dish.id, quantity=2)

    with pytest.raises(GuardrailViolationError) as exc_info:
        cart_service.swap_cart_item(seeded_db, user, old_dish_id=veg_dish.id, new_dish_id=nv_dish.id)
    assert exc_info.value.code == "DIET_VIOLATION"
    # Old veg item is still safely in the cart
    view = cart_service.view_cart(seeded_db, user)
    assert len(view.items) == 1 and view.items[0].dish_id == veg_dish.id and view.items[0].quantity == 2
