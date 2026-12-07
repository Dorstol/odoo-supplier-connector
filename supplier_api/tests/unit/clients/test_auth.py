from __future__ import annotations

import httpx
import pytest


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
async def test_products_require_api_key(
    anonymous: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await anonymous.get("/api/v1/products", headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "INVALID_API_KEY"


async def test_client_key_opens_catalog(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/products")).status_code == 200
