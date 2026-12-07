from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from beartype import beartype
from sqlalchemy import DateTime, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.products.models import Product


@beartype
class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, product: Product) -> Product:
        self.session.add(product)
        await self.session.flush()
        return product

    async def get_server_time(self) -> datetime:
        clock = func.clock_timestamp(type_=DateTime(timezone=True))
        return (await self.session.execute(select(clock))).scalar_one()

    async def list_changed(
        self, updated_since: datetime | None, limit: int, offset: int
    ) -> tuple[Sequence[Product], int]:
        query = select(Product)
        if updated_since is not None:
            query = query.where(Product.updated_at >= updated_since)
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        # Sorted by ID, not by date: a product changed while the client is paging can then only show
        # up twice. Sorted by date it would move to the end, and the next page would skip a product.
        products = await self.session.scalars(
            query.order_by(Product.id).limit(limit).offset(offset)
        )
        return products.all(), total or 0

    async def list_skus(self, skus: set[str]) -> set[str]:
        found = await self.session.scalars(select(Product.sku).where(Product.sku.in_(skus)))
        return set(found.all())

    async def lock_by_skus(self, skus: list[str]) -> dict[str, Product]:
        """Lock the rows in ID order, so that two orders with the same parts can't deadlock."""
        products = await self.session.scalars(
            select(Product)
            .where(Product.sku.in_(skus))
            .order_by(Product.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return {product.sku: product for product in products}
