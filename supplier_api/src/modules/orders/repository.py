from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from beartype import beartype
from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.orders.models import Order, OrderLine, OrderStatus


@beartype
class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_unless_exists(
        self,
        *,
        client_id: UUID,
        client_order_id: UUID,
        client_reference: str,
        now: datetime,
        lines: list[OrderLine],
    ) -> bool:
        """Return False if the client already has an order with this ID.

        The database decides, not a SELECT before the INSERT: two equal requests may come together.
        """
        order_id = await self.session.scalar(
            insert(Order)
            .values(
                client_id=client_id,
                client_order_id=client_order_id,
                client_reference=client_reference,
                status_changed_at=now,
            )
            .on_conflict_do_nothing(index_elements=["client_id", "client_order_id"])
            .returning(Order.id)
        )
        if order_id is None:
            return False
        for line in lines:
            line.order_id = order_id
        self.session.add_all(lines)
        await self.session.flush()
        return True

    async def get(
        self, client_id: UUID, client_order_id: UUID, *, lock: bool = False
    ) -> Order | None:
        query = select(Order).where(
            Order.client_id == client_id, Order.client_order_id == client_order_id
        )
        if lock:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(query)

    async def list_orders(
        self, client_id: UUID, limit: int, offset: int
    ) -> tuple[Sequence[Order], int]:
        query = select(Order).where(Order.client_id == client_id)
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        orders = await self.session.scalars(
            query.order_by(Order.sequence_number.desc()).limit(limit).offset(offset)
        )
        return orders.all(), total or 0

    async def lock_next_due(
        self, received_until: datetime, confirmed_until: datetime
    ) -> Order | None:
        return await self.session.scalar(
            select(Order)
            .where(
                or_(
                    and_(
                        Order.status == OrderStatus.RECEIVED,
                        Order.status_changed_at <= received_until,
                    ),
                    and_(
                        Order.status == OrderStatus.CONFIRMED,
                        Order.status_changed_at <= confirmed_until,
                    ),
                )
            )
            .order_by(Order.status_changed_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )

    async def flush(self) -> None:
        await self.session.flush()
