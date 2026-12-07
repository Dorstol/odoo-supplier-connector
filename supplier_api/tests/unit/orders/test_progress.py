from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.orders.service import OrderService
from src.modules.products.models import Product
from src.modules.products.repository import ProductRepository
from tests.conftest import make_order, make_product

URL = "/api/v1/orders"
NOON = datetime(2036, 12, 8, 12, tzinfo=UTC)


async def place(client: httpx.AsyncClient, *lines: tuple[str, int]) -> str:
    response = await client.post(URL, json=make_order(*lines))
    assert response.status_code == 201
    return f"{URL}/{response.json()['client_order_id']}"


async def get(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    order: dict[str, Any] = (await client.get(url)).json()
    return order


async def test_new_order_waits_before_confirmation(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 1))

    assert not await order_service.advance_next(datetime.now(UTC))
    assert (await get(client, url))["status"] == "received"


async def test_confirm_takes_what_is_in_stock(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product, filter_: Product
) -> None:
    url = await place(client, ("PADS", 10), ("FILTER", 2))

    assert await order_service.advance_next(NOON)

    order = await get(client, url)
    assert (order["status"], order["version"]) == ("confirmed", 2)
    assert [line["confirmed_quantity"] for line in order["lines"]] == [8, 2]
    assert order["lines"][0]["price"] == "42.90"
    # The longest lead time wins: 3 days for the pads, 1 for the filter.
    assert order["expected_date"] == "2036-12-11"
    assert (pads.stock, filter_.stock) == (0, 48)


async def test_same_sku_on_two_lines_shares_stock(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 5), ("PADS", 5))

    await order_service.advance_next(NOON)

    lines = (await get(client, url))["lines"]
    assert [line["confirmed_quantity"] for line in lines] == [5, 3]


async def test_nothing_in_stock_is_rejected(
    client: httpx.AsyncClient, order_service: OrderService, session: AsyncSession
) -> None:
    await ProductRepository(session).add(make_product("GONE", stock=0))
    url = await place(client, ("GONE", 1))

    await order_service.advance_next(NOON)

    order = await get(client, url)
    assert (order["status"], order["expected_date"]) == ("rejected", None)
    assert order["lines"][0]["confirmed_quantity"] == 0
    assert not await order_service.advance_next(NOON + timedelta(days=1))


async def test_ship_sets_tracking_number(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 1))
    await order_service.advance_next(NOON)

    assert not await order_service.advance_next(NOON)
    assert await order_service.advance_next(NOON + timedelta(hours=1))

    order = await get(client, url)
    assert (order["status"], order["version"]) == ("shipped", 3)
    assert order["tracking_number"]


async def test_cancel_confirmed_returns_stock(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 3), ("PADS", 2))
    await order_service.advance_next(NOON)
    assert pads.stock == 3

    response = await client.post(f"{url}/cancel")

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["version"]) == ("cancelled", 3)
    assert pads.stock == 8


async def test_cancel_twice_returns_200(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 3))
    await client.post(f"{url}/cancel")

    response = await client.post(f"{url}/cancel")

    assert (response.status_code, response.json()["version"]) == (200, 2)
    assert pads.stock == 8
    assert not await order_service.advance_next(NOON)


async def test_cancel_shipped_returns_409(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> None:
    url = await place(client, ("PADS", 3))
    await order_service.advance_next(NOON)
    await order_service.advance_next(NOON + timedelta(hours=1))

    response = await client.post(f"{url}/cancel")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ORDER_ALREADY_SHIPPED"


@pytest.mark.parametrize("method, suffix", [("GET", ""), ("POST", "/cancel")])
async def test_unknown_order_returns_404(
    client: httpx.AsyncClient, method: str, suffix: str
) -> None:
    url = f"{URL}/{make_order()['client_order_id']}{suffix}"

    response = await client.request(method, url)

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "ORDER_NOT_FOUND"
