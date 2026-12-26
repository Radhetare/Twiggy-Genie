"""Code-level guardrails shared by REST APIs and MCP tools."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.core.constants import normalize_allergens
from app.db.models import Dish, OrderConfirmation, Restaurant, User


class GuardrailViolationError(Exception):
    """Structured error raised when a hard code-level guardrail rejects an action."""

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": self.code,
            "message": self.message,
            "details": self.details,
        }


def as_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes (e.g. from SQLite) to UTC-aware datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def ensure_restaurant_open(restaurant: Restaurant) -> None:
    if not restaurant.is_open:
        raise GuardrailViolationError(
            code="RESTAURANT_CLOSED",
            message=f"Restaurant '{restaurant.name}' ({restaurant.id}) is currently closed.",
            status_code=409,
            details={"restaurant_id": restaurant.id, "open_hours": restaurant.open_hours},
        )


def ensure_dish_allowed_for_user(
    dish: Dish,
    user: User,
    *,
    extra_allergens: list[str] | set[str] | None = None,
) -> None:
    """Enforce hard diet and allergen gates purely from structured DB fields."""
    diet = (user.diet or "nonveg").strip().lower()
    veg_type = (dish.veg_type or "").strip().lower()

    if diet == "jain":
        if veg_type != "veg" or not dish.jain_friendly:
            raise GuardrailViolationError(
                code="DIET_VIOLATION",
                message=f"Dish '{dish.name}' ({dish.id}) is not Jain-friendly.",
                status_code=409,
                details={
                    "dish_id": dish.id,
                    "user_diet": diet,
                    "dish_veg_type": veg_type,
                    "jain_friendly": dish.jain_friendly,
                },
            )
    elif diet == "veg":
        if veg_type != "veg":
            raise GuardrailViolationError(
                code="DIET_VIOLATION",
                message=f"Dish '{dish.name}' ({dish.id}) violates your 'veg' diet preference.",
                status_code=409,
                details={"dish_id": dish.id, "user_diet": diet, "dish_veg_type": veg_type},
            )
    elif diet == "eggetarian":
        if veg_type not in {"veg", "egg"}:
            raise GuardrailViolationError(
                code="DIET_VIOLATION",
                message=f"Dish '{dish.name}' ({dish.id}) violates your 'eggetarian' diet preference.",
                status_code=409,
                details={"dish_id": dish.id, "user_diet": diet, "dish_veg_type": veg_type},
            )

    user_allergens = set(normalize_allergens(user.allergens))
    if extra_allergens:
        user_allergens |= set(normalize_allergens(list(extra_allergens)))
    dish_allergens = set(normalize_allergens(dish.allergens))
    conflicts = sorted(user_allergens & dish_allergens)
    if conflicts:
        raise GuardrailViolationError(
            code="ALLERGEN_VIOLATION",
            message=(
                f"Dish '{dish.name}' ({dish.id}) contains restricted allergen(s): "
                f"{', '.join(conflicts)}."
            ),
            status_code=409,
            details={"dish_id": dish.id, "conflicting_allergens": conflicts},
        )


def compute_preview_warnings(subtotal: int, user: User) -> tuple[bool, list[dict[str, Any]]]:
    """Return (requires_high_value_confirm, warnings)."""
    threshold = settings.high_value_threshold
    requires_high_value_confirm = subtotal > threshold
    warnings: list[dict[str, Any]] = []

    if requires_high_value_confirm:
        warnings.append(
            {
                "code": "HIGH_VALUE_ORDER",
                "message": (
                    f"Order total ₹{subtotal} exceeds ₹{threshold}. "
                    "Explicit high-value re-confirmation is required before placing the order."
                ),
                "details": {"subtotal": subtotal, "threshold": threshold},
            }
        )

    if user.default_budget > 0 and subtotal > user.default_budget:
        warnings.append(
            {
                "code": "BUDGET_EXCEEDED",
                "message": (
                    f"Order total ₹{subtotal} exceeds your default budget of ₹{user.default_budget}."
                ),
                "details": {"subtotal": subtotal, "default_budget": user.default_budget},
            }
        )

    return requires_high_value_confirm, warnings


def validate_confirmation_for_order(
    confirmation: OrderConfirmation | None,
    *,
    user_id: str,
    cart_version: int,
    subtotal: int,
    now: datetime | None = None,
) -> OrderConfirmation:
    """Validate confirmation ownership, single-use, expiry, cart version, and high-value gate."""
    current_time = as_utc(now or datetime.now(timezone.utc))

    if confirmation is None or confirmation.user_id != user_id:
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

    if as_utc(confirmation.expires_at) <= current_time:
        raise GuardrailViolationError(
            code="CONFIRMATION_EXPIRED",
            message="This confirmation ID has expired. Please preview the order again.",
            status_code=409,
        )

    if confirmation.cart_version != cart_version or confirmation.total_amount != subtotal:
        raise GuardrailViolationError(
            code="STALE_CONFIRMATION",
            message="Cart changed after preview. Please preview the order again for a fresh confirmation.",
            status_code=409,
            details={
                "confirmation_cart_version": confirmation.cart_version,
                "current_cart_version": cart_version,
            },
        )

    if confirmation.requires_high_value_confirm and not confirmation.high_value_confirmed:
        raise GuardrailViolationError(
            code="HIGH_VALUE_CONFIRM_REQUIRED",
            message=(
                f"Order total ₹{subtotal} exceeds ₹{settings.high_value_threshold}. "
                "Call confirm-high-value first before placing the order."
            ),
            status_code=409,
            details={
                "confirmation_id": confirmation.id,
                "subtotal": subtotal,
                "threshold": settings.high_value_threshold,
            },
        )

    return confirmation
