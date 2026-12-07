from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from src.core.schemas import BaseSchema
from src.modules.orders.models import OrderStatus


class OrderLineCreate(BaseSchema):
    line_ref: str = Field(min_length=1, max_length=64, description="Your ID of this line")
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(ge=1, le=100_000)


class OrderCreate(BaseSchema):
    client_order_id: UUID = Field(
        description="Your unique ID of the order. Sending the same order again is safe: "
        "the answer is the order created the first time."
    )
    client_reference: str = Field(max_length=64, description="Your order number, for people")
    lines: list[OrderLineCreate] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def check_line_refs(self) -> Self:
        if len({line.line_ref for line in self.lines}) < len(self.lines):
            raise ValueError("line_ref must be unique within the order")
        return self


class OrderLineResponse(BaseSchema):
    line_ref: str
    sku: str
    quantity: int
    confirmed_quantity: int | None
    price: Decimal | None


class OrderResponse(BaseSchema):
    client_order_id: UUID
    client_reference: str
    number: str
    status: OrderStatus
    version: int = Field(description="Grows with every change. Ignore a version you already have.")
    expected_date: date | None
    tracking_number: str | None
    created_at: datetime
    updated_at: datetime
    lines: list[OrderLineResponse]


class OrderPage(BaseSchema):
    items: list[OrderResponse]
    total: int
    limit: int
    offset: int
