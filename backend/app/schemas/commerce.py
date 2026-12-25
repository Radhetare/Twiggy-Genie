"""Pydantic schemas for restaurants, menus, cart, confirmations, and orders."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RestaurantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    city: str
    cuisine: str
    description: str
    lat: float
    lng: float
    rating: float
    open_hours: str
    is_open: bool
    price_band: int
    distance_km: float | None = None
    eta_minutes: int | None = None


class DishResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class MenuResponse(BaseModel):
    restaurant: RestaurantResponse
    dishes: list[DishResponse]


class CartAddRequest(BaseModel):
    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, ge=1, le=50)
    clear_existing: bool = False


class CartUpdateRequest(BaseModel):
    quantity: int = Field(ge=0, le=50)


class CartItemResponse(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    unit_price: int
    quantity: int
    line_total: int
    prep_minutes: int


class CartResponse(BaseModel):
    restaurant_id: str | None
    restaurant_name: str | None
    restaurant_is_open: bool | None
    version: int
    items: list[CartItemResponse]
    item_count: int
    subtotal: int
    estimated_prep_minutes: int


class GuardrailWarning(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class OrderPreviewResponse(BaseModel):
    confirmation_id: str
    cart_version: int
    restaurant_id: str
    restaurant_name: str
    items: list[CartItemResponse]
    subtotal: int
    eta_minutes: int
    delivery_address: str
    requires_high_value_confirm: bool
    high_value_confirmed: bool
    expires_at: datetime
    warnings: list[GuardrailWarning] = Field(default_factory=list)


class ConfirmHighValueRequest(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=64)


class ConfirmHighValueResponse(BaseModel):
    confirmation_id: str
    requires_high_value_confirm: bool
    high_value_confirmed: bool
    expires_at: datetime


class PlaceOrderRequest(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=64)
    delivery_address: str | None = Field(default=None, max_length=255)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dish_id: str
    dish_name: str
    unit_price: int
    quantity: int


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    restaurant_id: str
    restaurant_name: str | None = None
    status: str
    subtotal: int
    eta_minutes: int
    delivery_address: str
    confirmation_id: str | None
    created_at: datetime
    updated_at: datetime
    status_updated_at: datetime
    items: list[OrderItemResponse]
