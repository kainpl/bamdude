"""Schemas for the Kotushkin connection (device pairing) and filament price lookups."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class KotushkinPairing(BaseModel):
    """A pairing in flight. ``device_code`` is a secret and never leaves the backend."""

    user_code: str
    verification_uri: str
    verification_uri_complete: str
    interval: int
    expires_at: datetime


class KotushkinItemsUsage(BaseModel):
    """Filament kinds whose prices were opened in the last 7 days (Kotushkin allows 5)."""

    used: int
    max: int
    ids: list[int]
    next_free_at: datetime | None


class KotushkinStatus(BaseModel):
    connected: bool
    connected_at: datetime | None
    # Only for callers who may continue the pairing (settings:update).
    pairing: KotushkinPairing | None
    pairing_in_progress: bool
    items: KotushkinItemsUsage


KotushkinPollStatus = Literal[
    "authorization_pending",
    "slow_down",
    "access_denied",
    "expired_token",
    "complete",
]


class KotushkinPollResponse(BaseModel):
    status: KotushkinPollStatus
    connected: bool
    interval: int | None = None


class KotushkinSearchItem(BaseModel):
    id: int
    title: str | None
    brand: str | None
    material: str | None
    color: str | None
    weight_g: int | None
    diameter: str | None
    shops: int
    url: str | None


class KotushkinSearchResponse(BaseModel):
    total: int | None
    page: int | None
    items: list[KotushkinSearchItem]


class KotushkinOffer(BaseModel):
    shop: str | None
    title: str | None
    price: float | None
    old_price: float | None
    per_kg: float | None
    in_stock: bool
    url: str | None


class KotushkinItemResponse(BaseModel):
    id: int
    title: str | None
    brand: str | None
    material: str | None
    color: str | None
    weight_g: int | None
    url: str | None
    price: float | None
    per_kg: float | None
    in_stock: bool
    price_min: float | None
    price_max: float | None
    offers: list[KotushkinOffer]
