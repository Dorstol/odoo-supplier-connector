from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from src.core.schemas import BaseSchema


class ProductResponse(BaseSchema):
    sku: str
    ean: str
    name: str
    price: Decimal
    currency: str
    stock: int
    lead_time_days: int
    updated_at: datetime


class ProductPage(BaseSchema):
    items: list[ProductResponse]
    total: int
    limit: int
    offset: int
    server_time: datetime = Field(
        description="Supplier's clock before the query. Use it as `updated_since` next time."
    )


class ProductUpdate(BaseSchema):
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    stock: int | None = Field(default=None, ge=0, le=1_000_000)
