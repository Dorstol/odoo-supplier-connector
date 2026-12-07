from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from beartype import beartype

from src.core.config import settings
from src.modules.orders.exceptions import (
    OrderAlreadyExists,
    OrderAlreadyShipped,
    OrderNotFound,
    UnknownSku,
)
from src.modules.orders.models import Order, OrderLine, OrderStatus
from src.modules.orders.repository import OrderRepository
from src.modules.orders.schemas import OrderCreate, OrderPage, OrderResponse
from src.modules.products.service import ProductService
from src.modules.webhooks.service import WebhookService


@beartype
class OrderService:
    def __init__(
        self, repository: OrderRepository, products: ProductService, webhooks: WebhookService
    ) -> None:
        self.repository = repository
        self.products = products
        self.webhooks = webhooks

    async def create(self, client_id: UUID, data: OrderCreate) -> tuple[Order, bool]:
        """Return the order and whether this call created it."""
        unknown = await self.products.find_unknown_skus({line.sku for line in data.lines})
        if unknown:
            raise UnknownSku(f"Unknown SKU: {', '.join(sorted(unknown))}")
        created = await self.repository.add_unless_exists(
            client_id=client_id,
            client_order_id=data.client_order_id,
            client_reference=data.client_reference,
            now=datetime.now(UTC),
            lines=[
                OrderLine(
                    position=position, line_ref=line.line_ref, sku=line.sku, quantity=line.quantity
                )
                for position, line in enumerate(data.lines)
            ],
        )
        order = await self.get(client_id, data.client_order_id)
        if not created and not self._is_same(order, data):
            raise OrderAlreadyExists(
                f"Order {data.client_order_id} already exists with other lines ({order.number})"
            )
        return order, created

    async def get(self, client_id: UUID, client_order_id: UUID, *, lock: bool = False) -> Order:
        order = await self.repository.get(client_id, client_order_id, lock=lock)
        if order is None:
            raise OrderNotFound(f"No order {client_order_id}")
        return order

    async def list_orders(self, client_id: UUID, limit: int, offset: int) -> OrderPage:
        orders, total = await self.repository.list_orders(client_id, limit, offset)
        return OrderPage(
            items=[OrderResponse.model_validate(order) for order in orders],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def cancel(self, client_id: UUID, client_order_id: UUID) -> Order:
        order = await self.get(client_id, client_order_id, lock=True)
        if order.status is OrderStatus.SHIPPED:
            raise OrderAlreadyShipped(f"{order.number} is already shipped")
        if order.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED):
            return order
        if order.status is OrderStatus.CONFIRMED:
            products = await self.products.lock_by_skus([line.sku for line in order.lines])
            for line in order.lines:
                products[line.sku].stock += line.confirmed_quantity or 0
        await self._change_status(order, OrderStatus.CANCELLED, datetime.now(UTC))
        return order

    async def advance_next(self, now: datetime) -> bool:
        """Confirm or ship the order that has waited longest; False when none is due.

        One order per call and transaction: holding the stock of several orders could deadlock with
        a cancellation.
        """
        order = await self.repository.lock_next_due(
            received_until=now - timedelta(seconds=settings.confirm_after_seconds),
            confirmed_until=now - timedelta(seconds=settings.ship_after_seconds),
        )
        if order is None:
            return False
        if order.status is OrderStatus.RECEIVED:
            await self._confirm(order, now)
        else:
            order.tracking_number = f"MPX{order.sequence_number:09d}US"
            await self._change_status(order, OrderStatus.SHIPPED, now)
        return True

    async def _confirm(self, order: Order, now: datetime) -> None:
        products = await self.products.lock_by_skus([line.sku for line in order.lines])
        lead_times: list[int] = []
        for line in order.lines:
            product = products[line.sku]
            taken = min(line.quantity, product.stock)
            line.confirmed_quantity = taken
            line.price = product.price
            product.stock -= taken
            if taken:
                lead_times.append(product.lead_time_days)
        if lead_times:
            order.expected_date = now.date() + timedelta(days=max(lead_times))
            await self._change_status(order, OrderStatus.CONFIRMED, now)
        else:
            await self._change_status(order, OrderStatus.REJECTED, now)

    async def _change_status(self, order: Order, status: OrderStatus, now: datetime) -> None:
        order.status = status
        order.status_changed_at = now
        order.version += 1
        await self.repository.flush()
        await self.webhooks.enqueue(order.client_id, OrderResponse.model_validate(order), now)

    @staticmethod
    def _is_same(order: Order, data: OrderCreate) -> bool:
        old = {(line.line_ref, line.sku, line.quantity) for line in order.lines}
        return old == {(line.line_ref, line.sku, line.quantity) for line in data.lines}
