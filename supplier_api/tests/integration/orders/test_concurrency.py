"""Real commits on separate connections: this is what two requests at the same moment look like."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from src.core.security import hash_key
from src.modules.clients.models import Client
from src.modules.orders.dependencies import build_order_service
from src.modules.orders.models import Order, OrderLine
from src.modules.orders.schemas import OrderCreate
from src.modules.products.models import Product
from tests.conftest import make_order, make_product

NOON = datetime(2036, 12, 8, 12, tzinfo=UTC)


@pytest.fixture
async def buyer(engine: AsyncEngine) -> AsyncIterator[Client]:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    buyer = Client(
        name="Concurrent", api_key_hash=hash_key(str(uuid4())), webhook_url="", webhook_secret="x"
    )
    async with sessions.begin() as session:
        session.add_all([buyer, make_product("LAST", stock=1)])
    yield buyer
    async with sessions.begin() as session:
        for model in (OrderLine, Order, Product, Client):
            await session.execute(delete(model))


async def create(engine: AsyncEngine, buyer: Client, data: OrderCreate) -> bool:
    async with async_sessionmaker(engine, expire_on_commit=False).begin() as session:
        _, created = await build_order_service(session).create(buyer.id, data)
        return created


async def advance(engine: AsyncEngine) -> bool:
    async with async_sessionmaker(engine, expire_on_commit=False).begin() as session:
        return await build_order_service(session).advance_next(NOON)


async def test_concurrent_same_order_creates_one(engine: AsyncEngine, buyer: Client) -> None:
    data = OrderCreate.model_validate(make_order(("LAST", 1)))

    created = await asyncio.gather(*(create(engine, buyer, data) for _ in range(5)))

    assert sorted(created) == [False] * 4 + [True]
    async with engine.connect() as connection:
        assert await connection.scalar(select(func.count()).select_from(Order)) == 1
        assert await connection.scalar(select(func.count()).select_from(OrderLine)) == 1


async def test_two_orders_for_last_item_confirm_one(engine: AsyncEngine, buyer: Client) -> None:
    for _ in range(2):
        await create(engine, buyer, OrderCreate.model_validate(make_order(("LAST", 1))))

    assert all(await asyncio.gather(advance(engine), advance(engine)))

    async with engine.connect() as connection:
        statuses = (await connection.scalars(select(Order.status))).all()
        assert sorted(statuses) == ["confirmed", "rejected"]
        assert await connection.scalar(select(Product.stock)) == 0
