from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from src.core.database import SessionDep
from src.modules.products.repository import ProductRepository
from src.modules.products.service import ProductService


async def get_product_service(session: SessionDep) -> ProductService:
    return ProductService(ProductRepository(session))


ProductServiceDep = Annotated[ProductService, Depends(get_product_service)]
