from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.annotations import ClientFK, CreatedAt, UpdatedAt, UuidPK, enum_values
from src.core.database import Base


class OrderStatus(StrEnum):
    RECEIVED = "received"
    CONFIRMED = "confirmed"
    SHIPPED = "shipped"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        # The customer's UUID makes a repeated request find the first order instead of adding one.
        UniqueConstraint("client_id", "client_order_id"),
        Index("ix_orders_status_changed", "status", "status_changed_at"),
    )

    id: Mapped[UuidPK]
    client_id: Mapped[ClientFK]
    client_order_id: Mapped[UUID]
    client_reference: Mapped[str]
    sequence_number: Mapped[int] = mapped_column(Identity(), unique=True)
    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, name="order_status", values_callable=enum_values),
        default=OrderStatus.RECEIVED,
    )
    # Grows with every change, so that the customer can drop updates that arrive late.
    version: Mapped[int] = mapped_column(default=1)
    status_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expected_date: Mapped[date | None]
    tracking_number: Mapped[str | None]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]

    lines: Mapped[list[OrderLine]] = relationship(
        back_populates="order", order_by="OrderLine.position", lazy="selectin"
    )

    @property
    def number(self) -> str:
        return f"SO-{self.sequence_number:06d}"


class OrderLine(Base):
    __tablename__ = "order_lines"
    __table_args__ = (
        UniqueConstraint("order_id", "line_ref"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("confirmed_quantity BETWEEN 0 AND quantity", name="confirmed_in_range"),
    )

    id: Mapped[UuidPK]
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"), index=True)
    position: Mapped[int]
    line_ref: Mapped[str]
    sku: Mapped[str] = mapped_column(ForeignKey("products.sku"), index=True)
    quantity: Mapped[int]
    confirmed_quantity: Mapped[int | None]
    price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))

    order: Mapped[Order] = relationship(back_populates="lines")
