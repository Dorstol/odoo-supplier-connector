from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from src.core.config import settings
from src.core.database import get_session
from src.core.security import hash_key
from src.main import create_app
from src.modules.clients.models import Client
from src.modules.clients.repository import ClientRepository
from src.modules.orders.dependencies import build_order_service
from src.modules.orders.service import OrderService
from src.modules.products.models import Product
from src.modules.products.repository import ProductRepository

TEST_DB = "supplier_test"
API_KEY = "test-client-key"
ADMIN_HEADERS = {"X-Admin-Key": settings.supplier_admin_key}


@pytest.fixture(scope="session")
async def empty_test_database() -> str:
    url = make_url(settings.database_url)
    admin_engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with admin_engine.connect() as connection:
        await connection.execute(text(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)"))
        await connection.execute(text(f"CREATE DATABASE {TEST_DB}"))
    await admin_engine.dispose()
    return url.set(database=TEST_DB).render_as_string(hide_password=False)


@pytest.fixture(scope="session")
def database_url(empty_test_database: str) -> Iterator[str]:
    config = Config("alembic.ini")
    config.attributes["database_url"] = empty_test_database
    command.upgrade(config, "head")
    yield empty_test_database


@pytest.fixture(scope="session")
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session whose commits are undone after the test."""
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as session:
            yield session
        await transaction.rollback()


@pytest.fixture
async def anonymous(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    async def use_test_session() -> AsyncIterator[AsyncSession]:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    app = create_app()
    app.dependency_overrides[get_session] = use_test_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://supplier") as client:
        yield client


@pytest.fixture
async def customer(session: AsyncSession) -> Client:
    return await ClientRepository(session).add(
        Client(
            name="Northgate",
            api_key_hash=hash_key(API_KEY),
            webhook_url="http://odoo.test/webhook",
            webhook_secret="secret",
        )
    )


@pytest.fixture
def client(anonymous: httpx.AsyncClient, customer: Client) -> httpx.AsyncClient:
    anonymous.headers["X-API-Key"] = API_KEY
    return anonymous


@pytest.fixture
async def pads(session: AsyncSession) -> Product:
    return await ProductRepository(session).add(make_product("PADS", stock=8, lead_time_days=3))


@pytest.fixture
async def filter_(session: AsyncSession) -> Product:
    return await ProductRepository(session).add(make_product("FILTER", stock=50, lead_time_days=1))


def make_product(sku: str, *, stock: int = 10, lead_time_days: int = 2) -> Product:
    return Product(
        sku=sku,
        ean=f"EAN-{sku}",
        name=f"Part {sku}",
        price=Decimal("42.90"),
        currency="USD",
        stock=stock,
        lead_time_days=lead_time_days,
    )


def make_order(*lines: tuple[str, int], key: UUID | None = None) -> dict[str, Any]:
    return {
        "client_order_id": str(key or uuid4()),
        "client_reference": "P00012",
        "lines": [
            {"line_ref": str(index), "sku": sku, "quantity": quantity}
            for index, (sku, quantity) in enumerate(lines, start=1)
        ],
    }


@pytest.fixture
def order_service(session: AsyncSession) -> OrderService:
    return build_order_service(session)
