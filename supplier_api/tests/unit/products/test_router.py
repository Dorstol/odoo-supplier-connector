from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.products.models import Product
from src.modules.products.repository import ProductRepository
from tests.conftest import ADMIN_HEADERS, API_KEY, make_product


async def test_list_products_returns_catalog_fields(
    client: httpx.AsyncClient, pads: Product
) -> None:
    page = (await client.get("/api/v1/products")).json()

    assert page["total"] == 1
    item = page["items"][0]
    assert item.pop("updated_at")
    assert item == {
        "sku": "PADS",
        "ean": "EAN-PADS",
        "name": "Part PADS",
        "price": "42.90",
        "currency": "USD",
        "stock": 8,
        "lead_time_days": 3,
    }


async def test_list_products_filters_by_updated_since(
    client: httpx.AsyncClient, pads: Product, filter_: Product
) -> None:
    server_time = (await client.get("/api/v1/products")).json()["server_time"]
    await client.patch("/api/v1/admin/products/PADS", json={"stock": 5}, headers=ADMIN_HEADERS)

    page = (await client.get("/api/v1/products", params={"updated_since": server_time})).json()

    assert [item["sku"] for item in page["items"]] == ["PADS"]


async def test_paging_returns_every_product_when_one_changes_between_pages(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    for sku in ("A", "B", "C"):
        await ProductRepository(session).add(make_product(sku))
    first = (await client.get("/api/v1/products", params={"limit": 2})).json()["items"]
    await client.patch(
        f"/api/v1/admin/products/{first[0]['sku']}", json={"stock": 1}, headers=ADMIN_HEADERS
    )
    second = (await client.get("/api/v1/products", params={"limit": 2, "offset": 2})).json()

    assert {item["sku"] for item in first + second["items"]} == {"A", "B", "C"}


async def test_limit_over_200_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/products", params={"limit": 201})

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"


async def test_admin_patch_changes_stock_and_updated_at(
    client: httpx.AsyncClient, pads: Product
) -> None:
    before = (await client.get("/api/v1/products")).json()["items"][0]

    response = await client.patch(
        "/api/v1/admin/products/PADS", json={"stock": 3, "price": "45.50"}, headers=ADMIN_HEADERS
    )

    assert response.status_code == 200
    after = response.json()
    assert (after["stock"], after["price"]) == (3, "45.50")
    assert after["updated_at"] > before["updated_at"]


async def test_admin_patch_rejects_client_key(client: httpx.AsyncClient, pads: Product) -> None:
    response = await client.patch(
        "/api/v1/admin/products/PADS", json={"stock": 3}, headers={"X-Admin-Key": API_KEY}
    )

    assert response.status_code == 401


async def test_admin_patch_unknown_sku_returns_404(client: httpx.AsyncClient) -> None:
    response = await client.patch(
        "/api/v1/admin/products/NOPE", json={"stock": 3}, headers=ADMIN_HEADERS
    )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "PRODUCT_NOT_FOUND"
