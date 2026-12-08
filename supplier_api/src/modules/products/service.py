from __future__ import annotations

from datetime import datetime

from beartype import beartype

from src.modules.products.exceptions import ProductNotFound
from src.modules.products.models import Product
from src.modules.products.repository import ProductRepository
from src.modules.products.schemas import ProductPage, ProductResponse, ProductUpdate


@beartype
class ProductService:
    def __init__(self, repository: ProductRepository) -> None:
        self.repository = repository

    async def list_changed(
        self, updated_since: datetime | None, limit: int, offset: int
    ) -> ProductPage:
        server_time = await self.repository.get_server_time()
        products, total = await self.repository.list_changed(updated_since, limit, offset)
        return ProductPage(
            items=[ProductResponse.model_validate(product) for product in products],
            total=total,
            limit=limit,
            offset=offset,
            server_time=server_time,
        )

    async def find_unknown_skus(self, skus: set[str]) -> set[str]:
        return skus - await self.repository.list_skus(skus)

    async def lock_by_skus(self, skus: list[str]) -> dict[str, Product]:
        return await self.repository.lock_by_skus(skus)

    async def update(self, sku: str, data: ProductUpdate) -> Product:
        product = (await self.repository.lock_by_skus([sku])).get(sku)
        if product is None:
            raise ProductNotFound(f"No product with SKU {sku}")
        if data.price is not None:
            product.price = data.price
        if data.stock is not None:
            product.stock = data.stock
        return await self.repository.add(product)

    async def add_missing(self, products: list[Product]) -> None:
        known = await self.repository.list_skus({product.sku for product in products})
        for product in products:
            if product.sku not in known:
                await self.repository.add(product)
