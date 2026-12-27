"""Phase 4 tests: Genie agent, Gemini->Groq fallback, SSE streaming, and session isolation."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

import app.services.agent as agent_mod
import app.services.llm as llm_mod
from app.core.config import settings
from app.db.models import Dish, Restaurant
from app.db.seed import seed_database
from app.services.llm import LLMResponse, ToolCall


@pytest.fixture()
def agent_client(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    seed_database(db_session, settings.dataset_dir)
    test_factory = sessionmaker(
        bind=db_session.get_bind(), autoflush=False, autocommit=False, expire_on_commit=False
    )
    monkeypatch.setattr(agent_mod, "_session_factory", test_factory)
    return client


def _signup_headers(client: TestClient, email: str, *, diet: str = "nonveg") -> dict[str, str]:
    resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": "StrongPass1!",
            "city": "Bengaluru",
            "diet": diet,
            "default_budget": 5000,
        },
    )
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_line = "{}"
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[7:].strip()
            elif line.startswith("data: "):
                data_line = line[6:].strip()
        events.append((event_name, json.loads(data_line)))
    return events


def test_chat_requires_auth(agent_client: TestClient) -> None:
    assert agent_client.post("/api/chat", json={"message": "hi"}).status_code == 401


@pytest.mark.asyncio
async def test_llm_groq_to_gemini_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    llm_mod.reset_provider_cooldowns()
    monkeypatch.setattr(settings, "gemini_api_key", "real-gemini-key")
    monkeypatch.setattr(settings, "groq_api_key", "real-groq-key")

    gemini_ok = LLMResponse(provider="gemini", model="gemini-3.5-flash-lite", text="Fallback ok!")
    with (
        patch.object(llm_mod, "call_groq", new=AsyncMock(side_effect=RuntimeError("429 rate limited"))),
        patch.object(llm_mod, "call_gemini", new=AsyncMock(return_value=gemini_ok)) as gemini_mock,
    ):
        resp = await llm_mod.call_with_fallback([{"role": "user", "content": "hi"}], "sys")
        assert resp.provider == "gemini"
        assert resp.text == "Fallback ok!"
        gemini_mock.assert_awaited_once()
    llm_mod.reset_provider_cooldowns()


def test_chat_sse_tool_loop_cart_event_and_reset(agent_client: TestClient, db_session: Session) -> None:
    headers = _signup_headers(agent_client, "agent1@example.com")
    other_headers = _signup_headers(agent_client, "agent2@example.com")

    dish = db_session.scalar(
        select(Dish)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.is_open.is_(True))
        .order_by(Restaurant.id.asc(), Dish.id.asc())
    )
    assert dish is not None

    # Turn 1: model calls add_to_cart, then responds with confirmation text.
    side_effects = [
        LLMResponse(
            provider="gemini",
            model="gemini-2.5-flash-lite",
            tool_calls=[ToolCall(id="c1", name="add_to_cart", arguments={"dish_id": dish.id, "quantity": 1})],
        ),
        LLMResponse(
            provider="gemini",
            model="gemini-2.5-flash-lite",
            text=f"Added {dish.name} to your cart.",
        ),
    ]
    with patch.object(agent_mod, "call_with_fallback", new=AsyncMock(side_effect=side_effects)):
        resp = agent_client.post("/api/chat", headers=headers, json={"message": f"Add {dish.id}", "session_id": "s1"})
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    names = [e[0] for e in events]
    assert "meta" in names
    assert "tool_call" in names
    assert "cart" in names
    assert "tool_result" in names
    assert "delta" in names
    assert "done" in names

    # Cart snapshot event reflects the added item.
    cart_evt = next(d for n, d in events if n == "cart")
    assert cart_evt["item_count"] == 1

    # Persisted session listing & message transcript work for owner and isolate others.
    sessions = agent_client.get("/api/chat/sessions", headers=headers).json()
    assert len(sessions) == 1 and sessions[0]["id"] == "s1"
    transcript = agent_client.get("/api/chat/s1/messages", headers=headers).json()
    assert any(m["role"] == "user" for m in transcript)
    assert any(m["role"] == "assistant" for m in transcript)
    assert agent_client.get("/api/chat/s1/messages", headers=other_headers).status_code == 404
    assert agent_client.get("/api/chat/sessions", headers=other_headers).json() == []

    # Other user cannot clear agent1's session.
    other_del = agent_client.delete("/api/chat/s1", headers=other_headers)
    assert other_del.status_code == 200 and other_del.json()["cleared"] is False

    # Owner clears their session cleanly.
    own_del = agent_client.delete("/api/chat/s1", headers=headers)
    assert own_del.status_code == 200 and own_del.json()["cleared"] is True


def test_chat_guardrail_error_passthrough_and_missing_keys(
    agent_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _signup_headers(agent_client, "agentguard@example.com")
    closed_dish = db_session.scalar(select(Dish).where(Dish.restaurant_id == "R013").order_by(Dish.id.asc()))
    assert closed_dish is not None

    side_effects = [
        LLMResponse(
            provider="groq",
            model="llama-3.3-70b-versatile",
            tool_calls=[ToolCall(id="c2", name="add_to_cart", arguments={"dish_id": closed_dish.id})],
        ),
        LLMResponse(
            provider="groq",
            model="llama-3.3-70b-versatile",
            text="That restaurant is currently closed.",
        ),
    ]
    with patch.object(agent_mod, "call_with_fallback", new=AsyncMock(side_effect=side_effects)):
        resp = agent_client.post("/api/chat", headers=headers, json={"message": "Add closed item", "session_id": "s2"})
    events = _parse_sse(resp.text)
    tool_res = next(d for n, d in events if n == "tool_result")
    assert tool_res["is_error"] is True
    assert tool_res["result"]["error"] == "RESTAURANT_CLOSED"

    # When neither provider key is configured, SSE emits clear error event.
    monkeypatch.setattr(settings, "gemini_api_key", "your-gemini-api-key")
    monkeypatch.setattr(settings, "groq_api_key", "your-groq-api-key")
    no_key_resp = agent_client.post("/api/chat", headers=headers, json={"message": "find me veg food", "session_id": "s3"})
    no_key_events = _parse_sse(no_key_resp.text)
    assert no_key_events[-1][0] == "error"
    assert "GEMINI_API_KEY" in no_key_events[-1][1]["message"]


@pytest.mark.asyncio
async def test_api_keys_never_leak_in_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    secret_gemini = "SUPER_SECRET_GEMINI_KEY_12345"
    secret_groq = "SUPER_SECRET_GROQ_KEY_67890"
    monkeypatch.setattr(settings, "gemini_api_key", secret_gemini)
    monkeypatch.setattr(settings, "groq_api_key", secret_groq)

    req_g = httpx.Request("POST", f"https://example.com/v1?key={secret_gemini}")
    err_g = httpx.HTTPStatusError("404", request=req_g, response=httpx.Response(404, request=req_g))
    req_q = httpx.Request("POST", f"https://example.com/groq?key={secret_groq}")
    err_q = httpx.HTTPStatusError("404", request=req_q, response=httpx.Response(404, request=req_q))

    with (
        patch.object(llm_mod, "call_gemini", new=AsyncMock(side_effect=err_g)),
        patch.object(llm_mod, "call_groq", new=AsyncMock(side_effect=err_q)),
    ):
        with pytest.raises(llm_mod.LLMUnavailableError) as exc_info:
            await llm_mod.call_with_fallback([{"role": "user", "content": "hi"}], "sys")

    msg = str(exc_info.value)
    assert secret_gemini not in msg
    assert secret_groq not in msg
    assert "HTTP 404" in msg
