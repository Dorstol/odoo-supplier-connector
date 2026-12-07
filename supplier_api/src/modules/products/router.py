from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from src.core.schemas import ErrorResponse
from src.core.security import require_admin
from src.modules.clients.dependencies import require_client
from src.modules.products.dependencies import ProductServiceDep
from src.modules.products.models import Product
from src.modules.products.schemas import ProductPage, ProductResponse, ProductUpdate

router = APIRouter(
    prefix="/products",
    tags=["catalog"],
    dependencies=[Depends(require_client)],
    responses={401: {"model": ErrorResponse}},
)
admin_router = APIRouter(
    prefix="/admin/products",
    tags=["supplier staff"],
    dependencies=[Depends(require_admin)],
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
)


@router.get("", summary="List products, all or changed since a moment")
async def list_products(
    service: ProductServiceDep,
    updated_since: AwareDatetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProductPage:
    return await service.list_changed(updated_since, limit, offset)


@admin_router.patch("/{sku}", response_model=ProductResponse, summary="Change price or stock")
async def update_product(sku: str, data: ProductUpdate, service: ProductServiceDep) -> Product:
    return await service.update(sku, data)
