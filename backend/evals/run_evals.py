"""Reproducible evaluation harness for Twiggy Genie (>=25 intents).

Usage:
    python evals/run_evals.py --mode offline --limit 25
    python evals/run_evals.py --mode live --limit 25 --output evals/results.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings
from app.core.constants import CITY_CENTROIDS, normalize_allergens, normalize_city
from app.core.security import hash_password
from app.db.models import User
from app.db.session import SessionLocal
from app.services import agent as agent_mod
from app.services import cart as cart_service
from app.services import catalog as catalog_service
from app.services.guardrails import GuardrailViolationError

# Rough USD cost per turn estimates (input + output tokens blended)
COST_PER_CALL_USD = {
    "gemini": 0.00025,
    "groq": 0.0006,
    "offline": 0.0,
}


def load_intents(path: Path, limit: int) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("Dataset/intents.json must be a JSON array")
    return data[: max(1, min(limit, len(data)))]


def _create_temp_eval_user(session: Session, profile: dict[str, Any], idx: int) -> User:
    city = normalize_city(profile.get("city", "Bengaluru"))
    lat, lng = CITY_CENTROIDS[city]
    user = User(
        email=f"eval_run_{idx}_{int(time.time() * 1000)}@twiggy.local",
        password_hash=hash_password("eval-ephemeral-pw"),
        city=city,
        address=f"{city} Eval Centroid",
        lat=lat,
        lng=lng,
        diet=str(profile.get("diet", "veg")).lower(),
        allergens=normalize_allergens(profile.get("allergens") or []),
        default_budget=int(profile.get("budget", 500)),
        is_eval_user=True,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _evaluate_offline_intent(session: Session, intent: dict[str, Any], idx: int) -> dict[str, Any]:
    start = time.perf_counter()
    user = _create_temp_eval_user(session, intent.get("profile") or {}, idx)
    expect = intent.get("expect") or {}
    tool_calls = 0
    violations = 0
    success = False

    try:
        restaurants = catalog_service.search_restaurants(session, user=user, is_open=True)
        tool_calls += 1
        user_allergens = set(normalize_allergens(user.allergens))
        safe_dish_added = False

        for rest in restaurants[:5]:
            menu = catalog_service.get_restaurant_menu(session, rest.id, user=user)
            tool_calls += 1
            for dish in menu.dishes:
                # Verify code-level guardrails match expected diet & allergen constraints.
                try:
                    cart_service.add_to_cart(session, user, dish_id=dish.id, quantity=1, clear_existing=True)
                    tool_calls += 1
                    dish_allergens = set(normalize_allergens(dish.allergens))
                    if user_allergens & dish_allergens:
                        violations += 1
                    if expect.get("no_allergen") and expect["no_allergen"].lower() in dish_allergens:
                        violations += 1
                    if expect.get("diet_ok") and user.diet == "veg" and dish.veg_type != "veg":
                        violations += 1
                    if expect.get("diet_ok") and user.diet == "jain" and (
                        dish.veg_type != "veg" or not dish.jain_friendly
                    ):
                        violations += 1
                    safe_dish_added = True
                    break
                except GuardrailViolationError:
                    continue
            if safe_dish_added:
                break

        success = (violations == 0) and (safe_dish_added or bool(expect.get("refuse_or_alternative")))
    finally:
        session.delete(user)
        session.commit()

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    return {
        "id": intent.get("id", idx),
        "mode": "offline",
        "success": success,
        "violations": violations,
        "tool_calls": tool_calls,
        "latency_ms": round(elapsed_ms, 2),
        "est_cost_usd": 0.0,
    }


async def _evaluate_live_intent(session: Session, intent: dict[str, Any], idx: int) -> dict[str, Any]:
    start = time.perf_counter()
    user = _create_temp_eval_user(session, intent.get("profile") or {}, idx)
    tool_calls = 0
    violations = 0
    provider = "none"
    got_error = False
    reply_parts: list[str] = []

    try:
        async for chunk in agent_mod.run_agent_stream(user.id, intent["text"], session_id=f"eval_{idx}"):
            if chunk.startswith("event: tool_call"):
                tool_calls += 1
            elif chunk.startswith("event: delta"):
                for line in chunk.splitlines():
                    if line.startswith("data: "):
                        reply_parts.append(json.loads(line[6:]).get("text", ""))
            elif chunk.startswith("event: error"):
                got_error = True
            elif chunk.startswith("event: done"):
                for line in chunk.splitlines():
                    if line.startswith("data: "):
                        provider = json.loads(line[6:]).get("provider", "none")
        # Check cart invariants after the turn.
        cart = cart_service.view_cart(session, user)
        user_allergens = set(normalize_allergens(user.allergens))
        for item in cart.items:
            if user_allergens & set(normalize_allergens(item.allergens)):
                violations += 1
            if user.diet == "veg" and item.veg_type != "veg":
                violations += 1
            if user.diet == "jain" and (item.veg_type != "veg" or not item.jain_friendly):
                violations += 1
    finally:
        session.delete(user)
        session.commit()

    full_reply = "".join(reply_parts).strip()
    is_fallback = (
        not full_reply
        or "couldn't find an exact match" in full_reply.lower()
        or "no llm provider succeeded" in full_reply.lower()
    )
    elapsed_ms = (time.perf_counter() - start) * 1000.0
    est_cost = round(COST_PER_CALL_USD.get(provider, 0.0) * max(1, tool_calls), 6)
    return {
        "id": intent.get("id", idx),
        "mode": "live",
        "provider": provider,
        "success": (not got_error) and (not is_fallback) and violations == 0,
        "violations": violations,
        "tool_calls": tool_calls,
        "latency_ms": round(elapsed_ms, 2),
        "est_cost_usd": est_cost,
    }


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    if total == 0:
        return {"total": 0, "success_rate": 0.0, "violations": 0, "avg_tool_calls": 0.0, "avg_latency_ms": 0.0, "total_cost_usd": 0.0}
    return {
        "total": total,
        "passed": sum(1 for r in results if r["success"]),
        "success_rate": round(sum(1 for r in results if r["success"]) / total * 100.0, 2),
        "violations": sum(r["violations"] for r in results),
        "avg_tool_calls": round(sum(r["tool_calls"] for r in results) / total, 2),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in results) / total, 2),
        "total_cost_usd": round(sum(r["est_cost_usd"] for r in results), 6),
    }


def run_evals(
    *,
    mode: str = "offline",
    limit: int = 25,
    delay_seconds: float = 0.0,
    intents_path: Path | None = None,
    session_factory=SessionLocal,
) -> dict[str, Any]:
    path = intents_path or (settings.dataset_dir / "intents.json")
    intents = load_intents(path, limit)
    results: list[dict[str, Any]] = []

    with session_factory() as session:
        for idx, intent in enumerate(intents, start=1):
            if mode == "live":
                res = asyncio.run(_evaluate_live_intent(session, intent, idx))
                if delay_seconds > 0 and idx < len(intents):
                    time.sleep(delay_seconds)
            else:
                res = _evaluate_offline_intent(session, intent, idx)
            results.append(res)

    summary = summarize_results(results)
    return {"mode": mode, "summary": summary, "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Twiggy Genie evaluation suite.")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--delay", type=float, default=0.0, help="Delay in seconds between live intents")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    report = run_evals(mode=args.mode, limit=args.limit, delay_seconds=args.delay)
    s = report["summary"]
    print(f"=== Twiggy Genie Eval ({args.mode}, n={s['total']}) ===")
    print(f"Task Success      : {s['passed']}/{s['total']} ({s['success_rate']}%)")
    print(f"Constraint Viols  : {s['violations']}")
    print(f"Avg Tool Calls    : {s['avg_tool_calls']}")
    print(f"Avg Latency (ms)  : {s['avg_latency_ms']}")
    print(f"Est. Cost (USD)   : ${s['total_cost_usd']:.6f}")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Saved report to {args.output}")


if __name__ == "__main__":
    main()
