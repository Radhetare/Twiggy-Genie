"""Order preview, confirmation, placement, simulator, and cancellation service."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants import CANCELLABLE_STATUSES, ORDER_LIFECYCLE
from app.db.models import Cart, CartItem, Order, OrderConfirmation, OrderItem, Restaurant, User
from app.schemas.commerce import (
    ConfirmHighValueResponse,
    GuardrailWarning,
    OrderItemResponse,
    OrderPreviewResponse,
    OrderResponse,
)
from app.services.cart import get_or_create_cart, serialize_cart
from app.services.eta import estimate_eta_minutes, haversine_km
from app.services.guardrails import (
    GuardrailViolationError,
    as_utc,
    compute_preview_warnings,
    ensure_dish_allowed_for_user,
    ensure_restaurant_open,
    validate_confirmation_for_order,
)

AUTO_ADVANCE_SECONDS = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _validate_cart_for_order(session: Session, user: User):
    cart = get_or_create_cart(session, user)
    cart_items = list(
        session.scalars(
            select(CartItem)
            .where(CartItem.cart_id == cart.id)
            .order_by(CartItem.dish_id.asc())
        ).all()
    )
    if not cart_items or not cart.restaurant_id:
        raise GuardrailViolationError(
            code="EMPTY_CART",
            message="Your cart is empty. Add items before previewing or placing an order.",
            status_code=400,
        )

    restaurant = session.get(Restaurant, cart.restaurant_id)
    if restaurant is None:
        raise GuardrailViolationError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant '{cart.restaurant_id}' was not found.",
            status_code=404,
            details={"restaurant_id": cart.restaurant_id},
        )

    ensure_restaurant_open(restaurant)
    for row in cart_items:
        ensure_dish_allowed_for_user(row.dish, user)

    cart_view = serialize_cart(session, cart)
    distance_km = haversine_km(user.lat, user.lng, restaurant.lat, restaurant.lng)
    eta_minutes = estimate_eta_minutes(cart_view.estimated_prep_minutes, distance_km)
    return cart, cart_items, restaurant, cart_view, eta_minutes


def _to_order_response(session: Session, order: Order) -> OrderResponse:
    restaurant = session.get(Restaurant, order.restaurant_id)
    items = [OrderItemResponse.model_validate(item) for item in order.items]
    return OrderResponse(
        id=order.id,
        user_id=order.user_id,
        restaurant_id=order.restaurant_id,
        restaurant_name=restaurant.name if restaurant else None,
        status=order.status,
        subtotal=order.subtotal,
        eta_minutes=order.eta_minutes,
        delivery_address=order.delivery_address,
        confirmation_id=order.confirmation_id,
        created_at=order.created_at,
        updated_at=order.updated_at,
        status_updated_at=order.status_updated_at,
        items=items,
    )


def _maybe_auto_advance(session: Session, order: Order, now: datetime | None = None) -> bool:
    if order.status not in ORDER_LIFECYCLE or order.status == ORDER_LIFECYCLE[-1]:
        return False

    current_time = as_utc(now or _utcnow())
    last_ts = as_utc(order.status_updated_at)
    elapsed_seconds = (current_time - last_ts).total_seconds()
    steps = int(elapsed_seconds // AUTO_ADVANCE_SECONDS)
    if steps <= 0:
        return False

    current_idx = ORDER_LIFECYCLE.index(order.status)
    next_idx = min(current_idx + steps, len(ORDER_LIFECYCLE) - 1)
    if next_idx == current_idx:
        return False

    expected_status = order.status
    new_status = ORDER_LIFECYCLE[next_idx]
    boundary_ts = last_ts + timedelta(seconds=steps * AUTO_ADVANCE_SECONDS)
    if boundary_ts > current_time:
        boundary_ts = current_time

    res = session.execute(
        update(Order)
        .where(Order.id == order.id, Order.status == expected_status)
        .values(status=new_status, status_updated_at=boundary_ts, updated_at=current_time)
    )
    if res.rowcount != 1:
        session.rollback()
        session.refresh(order)
        return False
    session.commit()
    session.refresh(order)
    return True


def _get_user_order(session: Session, user: User, order_id: str) -> Order:
    order = session.get(Order, order_id)
    if order is None or order.user_id != user.id:
        raise GuardrailViolationError(
            code="ORDER_NOT_FOUND",
            message=f"Order '{order_id}' was not found.",
            status_code=404,
            details={"order_id": order_id},
        )
    return order


def preview_order(session: Session, user: User) -> OrderPreviewResponse:
    cart, _, restaurant, cart_view, eta_minutes = _validate_cart_for_order(session, user)
    requires_high_value_confirm, raw_warnings = compute_preview_warnings(cart_view.subtotal, user)

    now = _utcnow()
    expires_at = now + timedelta(seconds=settings.confirmation_ttl_seconds)
    confirmation = OrderConfirmation(
        user_id=user.id,
        cart_version=cart.version,
        total_amount=cart_view.subtotal,
        requires_high_value_confirm=requires_high_value_confirm,
        high_value_confirmed=False,
        expires_at=expires_at,
        created_at=now,
    )
    session.add(confirmation)
    session.commit()
    session.refresh(confirmation)

    delivery_address = user.address or f"{user.city} ({user.lat:.4f}, {user.lng:.4f})"
    return OrderPreviewResponse(
        confirmation_id=confirmation.id,
        cart_version=cart.version,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=cart_view.items,
        subtotal=cart_view.subtotal,
        eta_minutes=eta_minutes,
        delivery_address=delivery_address,
        requires_high_value_confirm=requires_high_value_confirm,
        high_value_confirmed=False,
        expires_at=confirmation.expires_at,
        warnings=[GuardrailWarning(**w) for w in raw_warnings],
    )


def confirm_high_value(
    session: Session,
    user: User,
    *,
    confirmation_id: str,
) -> ConfirmHighValueResponse:
    cart, _, _, cart_view, _ = _validate_cart_for_order(session, user)
    confirmation = session.get(OrderConfirmation, confirmation_id)
    now = _utcnow()

    if confirmation is None or confirmation.user_id != user.id:
        raise GuardrailViolationError(
            code="INVALID_CONFIRMATION",
            message="Confirmation ID not found for this user.",
            status_code=404,
        )
    if confirmation.used_at is not None:
        raise GuardrailViolationError(
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation ID has already been used.",
            status_code=409,
        )
    if as_utc(confirmation.expires_at) <= now:
        raise GuardrailViolationError(
            code="CONFIRMATION_EXPIRED",
            message="This confirmation ID has expired. Please preview the order again.",
            status_code=409,
        )
    if confirmation.cart_version != cart.version or confirmation.total_amount != cart_view.subtotal:
        raise GuardrailViolationError(
            code="STALE_CONFIRMATION",
            message="Cart changed after preview. Please preview the order again for a fresh confirmation.",
            status_code=409,
        )

    confirmation.high_value_confirmed = True
    session.commit()
    session.refresh(confirmation)
    return ConfirmHighValueResponse(
        confirmation_id=confirmation.id,
        requires_high_value_confirm=confirmation.requires_high_value_confirm,
        high_value_confirmed=confirmation.high_value_confirmed,
        expires_at=confirmation.expires_at,
    )


def place_order(
    session: Session,
    user: User,
    *,
    confirmation_id: str,
    delivery_address: str | None = None,
) -> OrderResponse:
    cart, cart_items, restaurant, cart_view, eta_minutes = _validate_cart_for_order(session, user)
    confirmation = session.get(OrderConfirmation, confirmation_id)
    now = _utcnow()

    validate_confirmation_for_order(
        confirmation,
        user_id=user.id,
        cart_version=cart.version,
        subtotal=cart_view.subtotal,
        now=now,
    )

    # Atomically claim the cart version before inserting any order row so two
    # concurrent checkouts (even with different confirmation IDs) cannot both succeed.
    expected_version = cart.version
    cart_claim = session.execute(
        update(Cart)
        .where(Cart.id == cart.id, Cart.version == expected_version)
        .values(restaurant_id=None, version=expected_version + 1, updated_at=now)
    )
    if cart_claim.rowcount != 1:
        session.rollback()
        raise GuardrailViolationError(
            code="STALE_CONFIRMATION",
            message="Cart changed during checkout. Please preview the order again.",
            status_code=409,
        )

    # Atomically consume the single-use confirmation token.
    conf_claim = session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.id == confirmation.id,
            OrderConfirmation.user_id == user.id,
            OrderConfirmation.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if conf_claim.rowcount != 1:
        session.rollback()
        raise GuardrailViolationError(
            code="CONFIRMATION_ALREADY_USED",
            message="This confirmation ID has already been used.",
            status_code=409,
        )

    address = (delivery_address or user.address or f"{user.city} ({user.lat:.4f}, {user.lng:.4f})").strip()
    order = Order(
        user_id=user.id,
        restaurant_id=restaurant.id,
        status="PLACED",
        subtotal=cart_view.subtotal,
        eta_minutes=eta_minutes,
        delivery_address=address,
        confirmation_id=confirmation.id,
        created_at=now,
        updated_at=now,
        status_updated_at=now,
    )
    session.add(order)
    session.flush()

    for row in cart_items:
        session.add(
            OrderItem(
                order_id=order.id,
                dish_id=row.dish.id,
                dish_name=row.dish.name,
                unit_price=int(row.dish.price),
                quantity=int(row.quantity),
            )
        )
        session.delete(row)

    session.commit()
    session.refresh(order)
    return _to_order_response(session, order)


def list_orders(session: Session, user: User) -> list[OrderResponse]:
    orders = list(
        session.scalars(
            select(Order)
            .where(Order.user_id == user.id)
            .order_by(Order.created_at.desc())
        ).all()
    )
    now = _utcnow()
    for order in orders:
        _maybe_auto_advance(session, order, now=now)
    return [_to_order_response(session, order) for order in orders]


def get_order(session: Session, user: User, order_id: str) -> OrderResponse:
    order = _get_user_order(session, user, order_id)
    _maybe_auto_advance(session, order)
    return _to_order_response(session, order)


def advance_order(session: Session, user: User, order_id: str) -> OrderResponse:
    order = _get_user_order(session, user, order_id)
    if order.status == "CANCELLED":
        raise GuardrailViolationError(
            code="ORDER_CANCELLED",
            message="Cancelled orders cannot be advanced.",
            status_code=409,
        )
    if order.status == ORDER_LIFECYCLE[-1]:
        raise GuardrailViolationError(
            code="ORDER_ALREADY_DELIVERED",
            message="Order has already been delivered.",
            status_code=409,
        )

    expected_status = order.status
    idx = ORDER_LIFECYCLE.index(expected_status)
    now = _utcnow()
    res = session.execute(
        update(Order)
        .where(Order.id == order.id, Order.status == expected_status)
        .values(status=ORDER_LIFECYCLE[idx + 1], status_updated_at=now, updated_at=now)
    )
    if res.rowcount != 1:
        session.rollback()
        raise GuardrailViolationError(
            code="ORDER_STATUS_CONFLICT",
            message="Order status changed concurrently. Please refresh and try again.",
            status_code=409,
        )
    session.commit()
    session.refresh(order)
    return _to_order_response(session, order)


def cancel_order(session: Session, user: User, order_id: str) -> OrderResponse:
    order = _get_user_order(session, user, order_id)
    _maybe_auto_advance(session, order)

    if order.status == "CANCELLED":
        raise GuardrailViolationError(
            code="ORDER_ALREADY_CANCELLED",
            message="This order is already cancelled.",
            status_code=409,
        )
    if order.status not in CANCELLABLE_STATUSES:
        raise GuardrailViolationError(
            code="ORDER_NOT_CANCELLABLE",
            message=f"Orders in status '{order.status}' cannot be cancelled.",
            status_code=409,
            details={"status": order.status},
        )

    now = _utcnow()
    order.status = "CANCELLED"
    order.status_updated_at = now
    order.updated_at = now
    session.commit()
    session.refresh(order)
    return _to_order_response(session, order)
