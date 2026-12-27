"""Authenticated order preview, confirmation, placement, tracking, and cancellation routes."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.core.config import settings
from app.db.models import User
from app.db.session import SessionLocal
from app.schemas.commerce import (
    ConfirmHighValueRequest,
    ConfirmHighValueResponse,
    OrderPreviewResponse,
    OrderResponse,
    PlaceOrderRequest,
)
from app.services.orders import (
    advance_order,
    cancel_order,
    confirm_high_value,
    get_order,
    list_orders,
    place_order,
    preview_order,
)

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("/preview", response_model=OrderPreviewResponse)
def preview(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderPreviewResponse:
    return preview_order(db, current_user)


@router.post("/confirm-high-value", response_model=ConfirmHighValueResponse)
def confirm_high_value_order(
    payload: ConfirmHighValueRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConfirmHighValueResponse:
    return confirm_high_value(db, current_user, confirmation_id=payload.confirmation_id)


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: PlaceOrderRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    return place_order(
        db,
        current_user,
        confirmation_id=payload.confirmation_id,
        delivery_address=payload.delivery_address,
    )


@router.get("", response_model=list[OrderResponse])
def get_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    return list_orders(db, current_user)


@router.get("/stream")
async def stream_order_status(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Push live order status transitions to the client via SSE (G3)."""
    user_id = current_user.id

    async def _event_gen():
        last_seen: dict[str, str] = {}
        while True:
            if await request.is_disconnected():
                break
            with SessionLocal() as db:
                user = db.get(User, user_id)
                if user is None:
                    break
                orders = list_orders(db, user)
                active_ids: set[str] = set()
                for o in orders:
                    prev = last_seen.get(o.id)
                    if prev is not None and prev != o.status:
                        payload = {
                            "order_id": o.id,
                            "restaurant_name": o.restaurant_name or o.restaurant_id,
                            "old_status": prev,
                            "status": o.status,
                            "eta_minutes": o.eta_minutes,
                        }
                        yield f"event: order_status\ndata: {json.dumps(payload)}\n\n"
                    last_seen[o.id] = o.status
                    if o.status not in {"DELIVERED", "CANCELLED"}:
                        active_ids.add(o.id)
            if not active_ids and last_seen:
                # Emit keepalive so EventSource stays responsive without busy polling.
                yield ": keepalive\n\n"
            await asyncio.sleep(5)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/{order_id}", response_model=OrderResponse)
def get_single_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    return get_order(db, current_user, order_id)


@router.post("/{order_id}/advance", response_model=OrderResponse)
def advance_single_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    if not settings.enable_order_simulator:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Order status simulator endpoint is disabled.",
        )
    return advance_order(db, current_user, order_id)


@router.post("/{order_id}/cancel", response_model=OrderResponse)
def cancel_single_order(
    order_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OrderResponse:
    return cancel_order(db, current_user, order_id)
