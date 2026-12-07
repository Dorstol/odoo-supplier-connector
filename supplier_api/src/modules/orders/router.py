from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from src.core.schemas import ErrorResponse
from src.modules.clients.dependencies import CurrentClient
from src.modules.orders.dependencies import OrderServiceDep
from src.modules.orders.models import Order
from src.modules.orders.schemas import OrderCreate, OrderPage, OrderResponse

router = APIRouter(prefix="/orders", tags=["orders"], responses={401: {"model": ErrorResponse}})


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Place an order; safe to repeat",
    responses={
        200: {"model": OrderResponse, "description": "This order was already placed"},
        409: {"model": ErrorResponse, "description": "Same client_order_id with other lines"},
        422: {"model": ErrorResponse, "description": "Unknown SKU or invalid data"},
    },
)
async def create_order(
    data: OrderCreate, client: CurrentClient, service: OrderServiceDep, response: Response
) -> Order:
    order, created = await service.create(client.id, data)
    if not created:
        response.status_code = status.HTTP_200_OK
    return order


@router.get("", summary="List your orders, newest first")
async def list_orders(
    client: CurrentClient,
    service: OrderServiceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OrderPage:
    return await service.list_orders(client.id, limit, offset)


@router.get(
    "/{client_order_id}",
    response_model=OrderResponse,
    summary="Get an order",
    responses={404: {"model": ErrorResponse}},
)
async def get_order(
    client_order_id: UUID, client: CurrentClient, service: OrderServiceDep
) -> Order:
    return await service.get(client.id, client_order_id)


@router.post(
    "/{client_order_id}/cancel",
    response_model=OrderResponse,
    summary="Cancel an order that is not shipped yet; safe to repeat",
    responses={
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse, "description": "Already shipped"},
    },
)
async def cancel_order(
    client_order_id: UUID, client: CurrentClient, service: OrderServiceDep
) -> Order:
    return await service.cancel(client.id, client_order_id)
