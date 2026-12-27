"""Cart service enforcing open-restaurant, diet, allergen, and single-restaurant rules."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Cart, CartItem, Dish, Restaurant, User
from app.schemas.commerce import CartItemResponse, CartResponse
from app.services.guardrails import (
    GuardrailViolationError,
    ensure_dish_allowed_for_user,
    ensure_restaurant_open,
)

MAX_ITEM_QUANTITY = 50


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def get_or_create_cart(session: Session, user: User) -> Cart:
    cart = session.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None:
        cart = Cart(user_id=user.id, restaurant_id=None, version=1, updated_at=_utcnow())
        session.add(cart)
        session.commit()
        session.refresh(cart)
    return cart


def serialize_cart(session: Session, cart: Cart) -> CartResponse:
    items = list(
        session.scalars(
            select(CartItem)
            .where(CartItem.cart_id == cart.id)
            .order_by(CartItem.dish_id.asc())
        ).all()
    )
    restaurant = session.get(Restaurant, cart.restaurant_id) if cart.restaurant_id else None

    serialized_items: list[CartItemResponse] = []
    subtotal = 0
    item_count = 0
    estimated_prep = 0

    for row in items:
        dish = row.dish
        line_total = int(dish.price) * int(row.quantity)
        subtotal += line_total
        item_count += int(row.quantity)
        estimated_prep = max(estimated_prep, int(dish.prep_minutes))
        serialized_items.append(
            CartItemResponse(
                dish_id=dish.id,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                spice_level=dish.spice_level,
                allergens=list(dish.allergens or []),
                unit_price=int(dish.price),
                quantity=int(row.quantity),
                line_total=line_total,
                prep_minutes=int(dish.prep_minutes),
            )
        )

    return CartResponse(
        restaurant_id=restaurant.id if restaurant else None,
        restaurant_name=restaurant.name if restaurant else None,
        restaurant_is_open=restaurant.is_open if restaurant else None,
        version=cart.version,
        items=serialized_items,
        item_count=item_count,
        subtotal=subtotal,
        estimated_prep_minutes=estimated_prep,
    )


def view_cart(session: Session, user: User) -> CartResponse:
    cart = get_or_create_cart(session, user)
    return serialize_cart(session, cart)


def add_to_cart(
    session: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int = 1,
    clear_existing: bool = False,
    extra_allergens: list[str] | set[str] | None = None,
) -> CartResponse:
    dish = session.get(Dish, dish_id)
    if dish is None:
        raise GuardrailViolationError(
            code="DISH_NOT_FOUND",
            message=f"Dish '{dish_id}' was not found.",
            status_code=404,
            details={"dish_id": dish_id},
        )

    restaurant = session.get(Restaurant, dish.restaurant_id)
    if restaurant is None:
        raise GuardrailViolationError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant '{dish.restaurant_id}' was not found.",
            status_code=404,
            details={"restaurant_id": dish.restaurant_id},
        )

    ensure_restaurant_open(restaurant)
    ensure_dish_allowed_for_user(dish, user, extra_allergens=extra_allergens)

    cart = get_or_create_cart(session, user)
    # Lock the cart row and reload committed state so concurrent adds serialize
    # and apply the single-restaurant rule against committed items.
    cart = session.execute(
        select(Cart)
        .where(Cart.id == cart.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    existing_items = list(
        session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    )

    if existing_items and cart.restaurant_id and cart.restaurant_id != restaurant.id:
        if not clear_existing:
            raise GuardrailViolationError(
                code="DIFFERENT_RESTAURANT",
                message=(
                    f"Cart already contains items from restaurant '{cart.restaurant_id}'. "
                    "Clear the cart or pass clear_existing=true to switch restaurants."
                ),
                status_code=409,
                details={
                    "current_restaurant_id": cart.restaurant_id,
                    "requested_restaurant_id": restaurant.id,
                },
            )
        for row in existing_items:
            session.delete(row)
        session.flush()
        existing_items = []

    target = next((row for row in existing_items if row.dish_id == dish.id), None)
    if target is not None:
        new_qty = target.quantity + quantity
        if new_qty > MAX_ITEM_QUANTITY:
            raise GuardrailViolationError(
                code="QUANTITY_LIMIT_EXCEEDED",
                message=f"Maximum quantity per dish is {MAX_ITEM_QUANTITY}.",
                status_code=400,
                details={"dish_id": dish.id, "max_quantity": MAX_ITEM_QUANTITY},
            )
        target.quantity = new_qty
    else:
        if quantity > MAX_ITEM_QUANTITY:
            raise GuardrailViolationError(
                code="QUANTITY_LIMIT_EXCEEDED",
                message=f"Maximum quantity per dish is {MAX_ITEM_QUANTITY}.",
                status_code=400,
                details={"dish_id": dish.id, "max_quantity": MAX_ITEM_QUANTITY},
            )
        session.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=quantity))

    cart.restaurant_id = restaurant.id
    cart.version += 1
    cart.updated_at = _utcnow()
    session.commit()
    session.refresh(cart)
    return serialize_cart(session, cart)


def update_cart_item(
    session: Session,
    user: User,
    *,
    dish_id: str,
    quantity: int,
) -> CartResponse:
    cart = get_or_create_cart(session, user)
    item = session.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
    )
    if item is None:
        raise GuardrailViolationError(
            code="CART_ITEM_NOT_FOUND",
            message=f"Dish '{dish_id}' is not in your cart.",
            status_code=404,
            details={"dish_id": dish_id},
        )

    if quantity <= 0:
        session.delete(item)
        session.flush()
        remaining = session.scalar(select(CartItem).where(CartItem.cart_id == cart.id))
        if remaining is None:
            cart.restaurant_id = None
    else:
        dish = item.dish
        restaurant = session.get(Restaurant, dish.restaurant_id)
        if restaurant is not None:
            ensure_restaurant_open(restaurant)
        ensure_dish_allowed_for_user(dish, user)
        if quantity > MAX_ITEM_QUANTITY:
            raise GuardrailViolationError(
                code="QUANTITY_LIMIT_EXCEEDED",
                message=f"Maximum quantity per dish is {MAX_ITEM_QUANTITY}.",
                status_code=400,
                details={"dish_id": dish_id, "max_quantity": MAX_ITEM_QUANTITY},
            )
        item.quantity = quantity

    cart.version += 1
    cart.updated_at = _utcnow()
    session.commit()
    session.refresh(cart)
    return serialize_cart(session, cart)


def remove_cart_item(session: Session, user: User, *, dish_id: str) -> CartResponse:
    return update_cart_item(session, user, dish_id=dish_id, quantity=0)


def clear_cart(session: Session, user: User) -> CartResponse:
    cart = get_or_create_cart(session, user)
    # Lock the cart row and reload committed state so concurrent adds serialize
    # and apply the single-restaurant rule against committed items.
    cart = session.execute(
        select(Cart)
        .where(Cart.id == cart.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()
    existing_items = list(
        session.scalars(select(CartItem).where(CartItem.cart_id == cart.id)).all()
    )
    for row in existing_items:
        session.delete(row)
    cart.restaurant_id = None
    cart.version += 1
    cart.updated_at = _utcnow()
    session.commit()
    session.refresh(cart)
    return serialize_cart(session, cart)


def swap_cart_item(
    session: Session,
    user: User,
    *,
    old_dish_id: str,
    new_dish_id: str,
    quantity: int | None = None,
    extra_allergens: list[str] | set[str] | None = None,
) -> CartResponse:
    """Atomically swap old_dish_id for new_dish_id after validating all guardrails first."""
    cart = get_or_create_cart(session, user)
    cart = session.execute(
        select(Cart)
        .where(Cart.id == cart.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()

    old_item = session.scalar(
        select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == old_dish_id)
    )
    if old_item is None:
        raise GuardrailViolationError(
            code="CART_ITEM_NOT_FOUND",
            message=f"Dish '{old_dish_id}' is not in your cart.",
            status_code=404,
            details={"dish_id": old_dish_id},
        )

    new_dish = session.get(Dish, new_dish_id)
    if new_dish is None:
        raise GuardrailViolationError(
            code="DISH_NOT_FOUND",
            message=f"Dish '{new_dish_id}' was not found.",
            status_code=404,
            details={"dish_id": new_dish_id},
        )

    new_restaurant = session.get(Restaurant, new_dish.restaurant_id)
    if new_restaurant is None:
        raise GuardrailViolationError(
            code="RESTAURANT_NOT_FOUND",
            message=f"Restaurant '{new_dish.restaurant_id}' was not found.",
            status_code=404,
            details={"restaurant_id": new_dish.restaurant_id},
        )

    # Validate replacement dish BEFORE deleting old item so cart stays intact on error.
    ensure_restaurant_open(new_restaurant)
    ensure_dish_allowed_for_user(new_dish, user, extra_allergens=extra_allergens)

    other_items = list(
        session.scalars(
            select(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id != old_dish_id)
        ).all()
    )
    if other_items and cart.restaurant_id and cart.restaurant_id != new_restaurant.id:
        raise GuardrailViolationError(
            code="DIFFERENT_RESTAURANT",
            message=(
                f"Cannot swap to a dish from restaurant '{new_restaurant.id}' while other items "
                f"from '{cart.restaurant_id}' remain in the cart."
            ),
            status_code=409,
            details={
                "current_restaurant_id": cart.restaurant_id,
                "requested_restaurant_id": new_restaurant.id,
            },
        )

    target_qty = int(quantity) if quantity is not None else int(old_item.quantity)
    if target_qty < 1 or target_qty > MAX_ITEM_QUANTITY:
        raise GuardrailViolationError(
            code="QUANTITY_LIMIT_EXCEEDED",
            message=f"Quantity must be between 1 and {MAX_ITEM_QUANTITY}.",
            status_code=400,
            details={"max_quantity": MAX_ITEM_QUANTITY},
        )

    session.delete(old_item)
    session.flush()

    existing_new = next((row for row in other_items if row.dish_id == new_dish.id), None)
    if existing_new is not None:
        merged = existing_new.quantity + target_qty
        if merged > MAX_ITEM_QUANTITY:
            session.rollback()
            raise GuardrailViolationError(
                code="QUANTITY_LIMIT_EXCEEDED",
                message=f"Maximum quantity per dish is {MAX_ITEM_QUANTITY}.",
                status_code=400,
                details={"dish_id": new_dish.id, "max_quantity": MAX_ITEM_QUANTITY},
            )
        existing_new.quantity = merged
    else:
        session.add(CartItem(cart_id=cart.id, dish_id=new_dish.id, quantity=target_qty))

    cart.restaurant_id = new_restaurant.id
    cart.version += 1
    cart.updated_at = _utcnow()
    session.commit()
    session.refresh(cart)
    return serialize_cart(session, cart)
