from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_session
from src.core.security import hash_key
from src.main import create_app
from src.modules.clients.models import Client
from src.modules.clients.repository import ClientRepository
from src.modules.products.models import Product
from tests.conftest import API_KEY, make_order

URL = "/api/v1/orders"


async def test_create_order_returns_201_with_version_1(
    client: httpx.AsyncClient, pads: Product
) -> None:
    data = make_order(("PADS", 10))

    response = await client.post(URL, json=data)

    assert response.status_code == 201
    order = response.json()
    assert order.pop("created_at") and order.pop("updated_at")
    assert order.pop("number").startswith("SO-")
    assert order == {
        "client_order_id": data["client_order_id"],
        "client_reference": "P00012",
        "status": "received",
        "version": 1,
        "expected_date": None,
        "tracking_number": None,
        "lines": [
            {
                "line_ref": "1",
                "sku": "PADS",
                "quantity": 10,
                "confirmed_quantity": None,
                "price": None,
            }
        ],
    }


async def test_same_order_again_returns_200_and_one_row(
    client: httpx.AsyncClient, pads: Product
) -> None:
    data = make_order(("PADS", 10))
    first = await client.post(URL, json=data)

    second = await client.post(URL, json=data)

    assert second.status_code == 200
    assert second.json()["number"] == first.json()["number"]
    assert (await client.get(URL)).json()["total"] == 1


async def test_same_uuid_other_contents_returns_409(
    client: httpx.AsyncClient, pads: Product
) -> None:
    key = uuid4()
    await client.post(URL, json=make_order(("PADS", 10), key=key))

    response = await client.post(URL, json=make_order(("PADS", 11), key=key))

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ORDER_ALREADY_EXISTS"


async def test_unknown_sku_returns_422_and_names_it(
    client: httpx.AsyncClient, pads: Product
) -> None:
    response = await client.post(URL, json=make_order(("PADS", 1), ("NOPE", 1)))

    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "UNKNOWN_SKU", "message": "Unknown SKU: NOPE"}


async def test_repeated_line_ref_returns_422(client: httpx.AsyncClient, pads: Product) -> None:
    data = make_order(("PADS", 1), ("PADS", 2))
    data["lines"][1]["line_ref"] = "1"

    assert (await client.post(URL, json=data)).status_code == 422


async def test_client_cannot_see_other_clients_order(
    client: httpx.AsyncClient, session: AsyncSession, pads: Product
) -> None:
    await ClientRepository(session).add(
        Client(name="Other", api_key_hash=hash_key("other"), webhook_url="", webhook_secret="x")
    )
    data = make_order(("PADS", 1))
    await client.post(URL, json=data)
    headers = {"X-API-Key": "other"}

    response = await client.get(f"{URL}/{data['client_order_id']}", headers=headers)

    assert response.status_code == 404
    assert (await client.get(URL, headers=headers)).json()["total"] == 0


async def test_failed_commit_is_not_reported_as_created(
    session: AsyncSession, customer: Client, pads: Product
) -> None:
    async def session_with_failing_commit() -> AsyncIterator[AsyncSession]:
        yield session
        raise RuntimeError("commit failed")

    app = create_app()
    app.dependency_overrides[get_session] = session_with_failing_commit
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://supplier") as client:
        response = await client.post(
            URL, json=make_order(("PADS", 1)), headers={"X-API-Key": API_KEY}
        )

    assert response.status_code == 500
