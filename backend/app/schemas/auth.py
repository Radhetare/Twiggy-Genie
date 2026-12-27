"""Pydantic schemas for auth, profile, and eval token routes."""

from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.constants import normalize_allergens, normalize_city

DietType = Literal["veg", "jain", "eggetarian", "nonveg"]
MAX_BCRYPT_PASSWORD_BYTES = 72
MAX_ADDRESS_LENGTH = 255
MAX_INT32 = 2_147_483_647


def _validate_finite_coord(value: float | None) -> float | None:
    if value is not None and not math.isfinite(value):
        raise ValueError("Coordinate must be a finite number")
    return value


class SignupRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    city: str = "Bengaluru"
    address: str = Field(default="", max_length=MAX_ADDRESS_LENGTH)
    lat: float | None = None
    lng: float | None = None
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    default_budget: int = Field(default=500, ge=0, le=MAX_INT32)

    @field_validator("lat", "lng")
    @classmethod
    def _validate_coords(cls, value: float | None) -> float | None:
        return _validate_finite_coord(value)

    @field_validator("password")
    @classmethod
    def _validate_password_policy(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BCRYPT_PASSWORD_BYTES:
            raise ValueError(f"Password must not exceed {MAX_BCRYPT_PASSWORD_BYTES} UTF-8 bytes")
        missing: list[str] = []
        if not re.search(r"[a-z]", value):
            missing.append("one lowercase letter")
        if not re.search(r"[A-Z]", value):
            missing.append("one uppercase letter")
        if not re.search(r"\d", value):
            missing.append("one number")
        if not re.search(r"[^A-Za-z0-9]", value):
            missing.append("one special character")
        if missing:
            raise ValueError(f"Password must include at least {', '.join(missing)}")
        return value

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        return normalize_city(value)

    @field_validator("allergens")
    @classmethod
    def _validate_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    city: str
    address: str
    lat: float
    lng: float
    diet: DietType
    allergens: list[str]
    default_budget: int
    is_eval_user: bool


class ProfileUpdateRequest(BaseModel):
    city: str | None = None
    address: str | None = Field(default=None, max_length=MAX_ADDRESS_LENGTH)
    lat: float | None = None
    lng: float | None = None
    diet: DietType | None = None
    allergens: list[str] | None = None
    default_budget: int | None = Field(default=None, ge=0, le=MAX_INT32)

    @field_validator("lat", "lng")
    @classmethod
    def _validate_coords(cls, value: float | None) -> float | None:
        return _validate_finite_coord(value)

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_city(value)

    @field_validator("allergens")
    @classmethod
    def _validate_allergens(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return normalize_allergens(value)

    @model_validator(mode="after")
    def _reject_explicit_nulls(self) -> ProfileUpdateRequest:
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null")
        return self


class AuthResponse(BaseModel):
    token: str
    user: ProfileResponse


class EvalTokenRequest(BaseModel):
    diet: DietType = "veg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = Field(default=500, ge=0, le=MAX_INT32)

    @field_validator("city")
    @classmethod
    def _validate_city(cls, value: str) -> str:
        return normalize_city(value)

    @field_validator("allergens")
    @classmethod
    def _validate_allergens(cls, value: list[str]) -> list[str]:
        return normalize_allergens(value)


class EvalTokenResponse(BaseModel):
    token: str
