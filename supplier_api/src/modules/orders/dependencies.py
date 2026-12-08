from __future__ import annotations

from typing import Annotated

from beartype import beartype
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import SessionDep
from src.modules.orders.repository import OrderRepository
from src.modules.orders.service import OrderService
from src.modules.products.repository import ProductRepository
from src.modules.products.service import ProductService
from src.modules.webhooks.dependencies import build_webhook_service


@beartype
def build_order_service(session: AsyncSession) -> OrderService:
    return OrderService(
        OrderRepository(session),
        ProductService(ProductRepository(session)),
        build_webhook_service(session),
    )


async def get_order_service(session: SessionDep) -> OrderService:
    return build_order_service(session)


OrderServiceDep = Annotated[OrderService, Depends(get_order_service)]
