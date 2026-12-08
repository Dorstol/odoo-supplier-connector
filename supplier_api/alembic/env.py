from __future__ import annotations

import asyncio

from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import context
from src.core.config import settings
from src.core.database import Base
from src.modules.clients.models import Client
from src.modules.orders.models import Order
from src.modules.products.models import Product
from src.modules.webhooks.models import WebhookDelivery

# Importing a model adds its table to Base.metadata.
MODELS = (Client, Order, Product, WebhookDelivery)


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    # Tests pass the URL of their own database.
    url = context.config.attributes.get("database_url", settings.database_url)
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


asyncio.run(main())
