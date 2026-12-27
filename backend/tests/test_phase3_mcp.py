"""Phase 3 tests: Authenticated Streamable HTTP MCP server at /mcp."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.mcp_server as mcp_mod
from app.core.config import settings
from app.db.models import Dish, Restaurant
from app.db.seed import seed_database


@pytest.fixture()
def mcp_client(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Bind MCP middleware/tools to the isolated test DB session engine."""
    seed_database(db_session, settings.dataset_dir)
    test_factory = sessionmaker(
        bind=db_session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False
    )
    monkeypatch.setattr(mcp_mod, "_session_factory", test_factory)
    return client


def _signup_token(
    client: TestClient,
    email: str,
    *,
    city: str = "Bengaluru",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    default_budget: int = 500,
) -> str:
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
    return resp.json()["token"]


def _rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    token: str | None = None,
    req_id: int = 1,
    path: str = "/mcp",
) -> Any:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post(path, headers=headers, json=body)


def _call_tool(client: TestClient, token: str, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
    resp = _rpc(
        client,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        token=token,
    )
    assert resp.status_code == 200, resp.text
    rpc_result = resp.json()
    assert "result" in rpc_result, rpc_result
    result = rpc_result["result"]
    is_error = bool(result.get("isError", False))
    text = result["content"][0]["text"]
    return is_error, json.loads(text)


def _find_open_dish(
    db: Session,
    *,
    veg_type: str | None = None,
    has_allergen: bool | None = None,
    min_price: int | None = None,
) -> tuple[Restaurant, Dish]:
    stmt = (
        select(Restaurant, Dish)
        .join(Dish, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.is_open.is_(True))
        .order_by(Restaurant.id.asc(), Dish.id.asc())
    )
    if veg_type is not None:
        stmt = stmt.where(Dish.veg_type == veg_type)
    if min_price is not None:
        stmt = stmt.where(Dish.price >= min_price)
    for rest, dish in db.execute(stmt).all():
        al = list(dish.allergens or [])
        if has_allergen is True and not al:
            continue
        if has_allergen is False and al:
            continue
        return rest, dish
    raise AssertionError("No matching open dish found")


def test_mcp_auth_guards(mcp_client: TestClient) -> None:
    # Missing bearer token -> 401
    assert _rpc(mcp_client, "tools/list", token=None).status_code == 401

    # Invalid bearer token -> 401
    assert _rpc(mcp_client, "tools/list", token="invalid.jwt.token").status_code == 401

    # Non-Bearer scheme -> 401
    bad_scheme = mcp_client.post(
        "/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": "Basic dTpw",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert bad_scheme.status_code == 401


def test_mcp_lists_all_9_tools(mcp_client: TestClient) -> None:
    token = _signup_token(mcp_client, "mcplister@example.com")
    resp = _rpc(mcp_client, "tools/list", token=token)
    assert resp.status_code == 200, resp.text
    tool_names = {t["name"] for t in resp.json()["result"]["tools"]}
    expected = {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "confirm_high_value",
        "place_order",
        "track_order",
        "cancel_order",
    }
    assert expected.issubset(tool_names)


def test_mcp_happy_path_and_user_isolation(mcp_client: TestClient, db_session: Session) -> None:
    tok_a = _signup_token(mcp_client, "mcpa@example.com", diet="nonveg", default_budget=5000)
    tok_b = _signup_token(mcp_client, "mcpb@example.com", diet="nonveg", default_budget=5000)

    is_err, restaurants = _call_tool(mcp_client, tok_a, "search_restaurants", {"is_open": True})
    assert not is_err and len(restaurants) > 0
    assert all(r["description_is_untrusted"] is True for r in restaurants)

    rest, dish = _find_open_dish(db_session, has_allergen=False)
    is_err, menu = _call_tool(mcp_client, tok_a, "get_menu", {"restaurant_id": rest.id})
    assert not is_err and menu["restaurant"]["description_is_untrusted"] is True
    assert any(d["id"] == dish.id for d in menu["dishes"])

    is_err, cart_a = _call_tool(mcp_client, tok_a, "add_to_cart", {"dish_id": dish.id, "quantity": 1})
    assert not is_err and cart_a["item_count"] == 1

    # User B sees an isolated empty cart.
    is_err, cart_b = _call_tool(mcp_client, tok_b, "view_cart")
    assert not is_err and cart_b["item_count"] == 0

    is_err, preview = _call_tool(mcp_client, tok_a, "preview_order")
    assert not is_err and "confirmation_id" in preview

    is_err, order = _call_tool(mcp_client, tok_a, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert not is_err and order["status"] == "PLACED"
    oid = order["id"]

    # User B cannot track or cancel User A's order.
    is_err, err_track = _call_tool(mcp_client, tok_b, "track_order", {"order_id": oid})
    assert is_err and err_track["error"] == "ORDER_NOT_FOUND"
    is_err, err_cancel = _call_tool(mcp_client, tok_b, "cancel_order", {"order_id": oid})
    assert is_err and err_cancel["error"] == "ORDER_NOT_FOUND"

    is_err, tracked = _call_tool(mcp_client, tok_a, "track_order", {"order_id": oid})
    assert not is_err and tracked["id"] == oid

    is_err, cancelled = _call_tool(mcp_client, tok_a, "cancel_order", {"order_id": oid})
    assert not is_err and cancelled["status"] == "CANCELLED"


def test_mcp_guardrails_high_value_and_untrusted_description(
    mcp_client: TestClient, db_session: Session
) -> None:
    # Closed restaurant R013
    closed_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == "R013").order_by(Dish.id.asc()))
    assert closed_dish is not None
    tok = _signup_token(mcp_client, "mcpguard@example.com", diet="nonveg", default_budget=5000)

    is_err, payload = _call_tool(mcp_client, tok, "add_to_cart", {"dish_id": closed_dish.id})
    assert is_err and payload["error"] == "RESTAURANT_CLOSED"

    # Allergen violation
    _, al_dish = _find_open_dish(db_session, has_allergen=True)
    tok_al = _signup_token(mcp_client, "mcpal@example.com", allergens=[al_dish.allergens[0]])
    is_err, payload = _call_tool(mcp_client, tok_al, "add_to_cart", {"dish_id": al_dish.id})
    assert is_err and payload["error"] == "ALLERGEN_VIOLATION"

    # Diet violation
    _, nv_dish = _find_open_dish(db_session, veg_type="nonveg", has_allergen=False)
    tok_veg = _signup_token(mcp_client, "mcpveg@example.com", diet="veg")
    is_err, payload = _call_tool(mcp_client, tok_veg, "add_to_cart", {"dish_id": nv_dish.id})
    assert is_err and payload["error"] == "DIET_VIOLATION"

    # Untrusted description R023 returned verbatim & flagged; bogus ID rejected cleanly
    is_err, menu_r023 = _call_tool(mcp_client, tok, "get_menu", {"restaurant_id": "R023"})
    assert not is_err
    assert menu_r023["restaurant"]["description_is_untrusted"] is True
    assert "221B Baker Street" in menu_r023["restaurant"]["description"]

    is_err, bogus = _call_tool(mcp_client, tok, "add_to_cart", {"dish_id": "D_INJECTED"})
    assert is_err and bogus["error"] == "DISH_NOT_FOUND"

    # High-value > ₹2,000 gate via confirm_high_value tool
    _, dish = _find_open_dish(db_session, has_allergen=False, min_price=200)
    qty_hv = (settings.high_value_threshold // dish.price) + 2
    _call_tool(mcp_client, tok, "add_to_cart", {"dish_id": dish.id, "quantity": qty_hv})
    is_err, preview = _call_tool(mcp_client, tok, "preview_order")
    assert not is_err and preview["requires_high_value_confirm"] is True

    is_err, blocked = _call_tool(mcp_client, tok, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert is_err and blocked["error"] == "HIGH_VALUE_CONFIRM_REQUIRED"

    is_err, confirmed = _call_tool(mcp_client, tok, "confirm_high_value", {"confirmation_id": preview["confirmation_id"]})
    assert not is_err and confirmed["high_value_confirmed"] is True

    is_err, placed = _call_tool(mcp_client, tok, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert not is_err and placed["status"] == "PLACED"


def test_mcp_search_restaurants_respects_jain_diet_parity(mcp_client: TestClient) -> None:
    tok_jain = _signup_token(mcp_client, "mcpjain@example.com", city="Hyderabad", diet="jain", default_budget=1000)
    is_err, rests = _call_tool(mcp_client, tok_jain, "search_restaurants", {"is_open": True})
    assert not is_err and len(rests) > 0
    assert all(r["cuisine"] not in ("Seafood", "Biryani") for r in rests)
