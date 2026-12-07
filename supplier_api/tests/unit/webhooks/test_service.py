from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.orders.service import OrderService
from src.modules.products.models import Product
from src.modules.webhooks.dependencies import build_webhook_service
from src.modules.webhooks.models import DeliveryStatus, WebhookDelivery
from src.modules.webhooks.service import RETRY_SECONDS, WebhookService, sign
from tests.conftest import make_order

NOON = datetime(2036, 12, 8, 12, tzinfo=UTC)


class Receiver:
    """Plays the customer's webhook endpoint."""

    def __init__(self) -> None:
        self.status_code = 200
        self.requests: list[httpx.Request] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status_code == 0:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(self.status_code)

    def read(self, read: Callable[[httpx.Request], Any]) -> list[Any]:
        return [read(request) for request in self.requests]


@pytest.fixture
def receiver() -> Receiver:
    return Receiver()


@pytest.fixture
def webhook_service(session: AsyncSession) -> WebhookService:
    return build_webhook_service(session)


@pytest.fixture
async def confirmed_order(
    client: httpx.AsyncClient, order_service: OrderService, pads: Product
) -> str:
    order = (await client.post("/api/v1/orders", json=make_order(("PADS", 10)))).json()
    await order_service.advance_next(NOON)
    key: str = order["client_order_id"]
    return key


async def get_deliveries(session: AsyncSession) -> list[WebhookDelivery]:
    return list((await session.scalars(select(WebhookDelivery))).all())


def test_sign_matches_known_value() -> None:
    # printf '1765100000.{"event_id":"1"}' | openssl dgst -sha256 -hmac 'secret'
    expected = "sha256=3f13608b6200d7b9288ec088918a3693ab62c7176799ffe97ef3d34963fec160"

    assert sign("secret", 1765100000, b'{"event_id":"1"}') == expected


async def test_each_order_change_adds_one_delivery(
    client: httpx.AsyncClient,
    order_service: OrderService,
    session: AsyncSession,
    confirmed_order: str,
) -> None:
    await order_service.advance_next(NOON + timedelta(hours=1))

    payloads = [delivery.payload for delivery in await get_deliveries(session)]

    assert sorted(payload["version"] for payload in payloads) == [2, 3]
    current = (await client.get(f"/api/v1/orders/{confirmed_order}")).json()
    assert current in payloads


async def test_rolled_back_order_leaves_no_delivery(
    order_service: OrderService, session: AsyncSession, client: httpx.AsyncClient, pads: Product
) -> None:
    await client.post("/api/v1/orders", json=make_order(("PADS", 10)))
    savepoint = await session.begin_nested()
    await order_service.advance_next(NOON)
    assert len(await get_deliveries(session)) == 1

    await savepoint.rollback()

    assert not await get_deliveries(session)


async def test_delivery_sends_signed_event(
    receiver: Receiver, webhook_service: WebhookService, confirmed_order: str
) -> None:
    assert await webhook_service.deliver_next(receiver.http, NOON)

    request = receiver.requests[0]
    assert request.url == "http://odoo.test/webhook"
    event = json.loads(request.content)
    assert event["type"] == "order.updated"
    assert event["order"]["client_order_id"] == confirmed_order
    timestamp = int(request.headers["X-Supplier-Timestamp"])
    assert timestamp == int(NOON.timestamp())
    assert request.headers["X-Supplier-Signature"] == sign("secret", timestamp, request.content)
    assert not await webhook_service.deliver_next(receiver.http, NOON + timedelta(days=1))


@pytest.mark.parametrize("status_code", [0, 302, 401, 500])
async def test_failed_delivery_is_retried_after_10_seconds(
    receiver: Receiver, webhook_service: WebhookService, confirmed_order: str, status_code: int
) -> None:
    receiver.status_code = status_code
    await webhook_service.deliver_next(receiver.http, NOON)

    assert not await webhook_service.deliver_next(receiver.http, NOON + timedelta(seconds=9))
    assert await webhook_service.deliver_next(receiver.http, NOON + timedelta(seconds=10))


async def test_retry_has_fresh_timestamp_and_same_event_id(
    receiver: Receiver, webhook_service: WebhookService, confirmed_order: str
) -> None:
    receiver.status_code = 500
    for seconds in (0, 10):
        await webhook_service.deliver_next(receiver.http, NOON + timedelta(seconds=seconds))

    first, second = receiver.read(lambda r: int(r.headers["X-Supplier-Timestamp"]))
    assert second - first == 10
    first, second = receiver.read(lambda r: json.loads(r.content)["event_id"])
    assert first == second


async def test_delivery_fails_after_last_attempt(
    receiver: Receiver,
    webhook_service: WebhookService,
    session: AsyncSession,
    confirmed_order: str,
) -> None:
    receiver.status_code = 500
    now = NOON
    for seconds in [*RETRY_SECONDS, 0]:
        assert await webhook_service.deliver_next(receiver.http, now)
        now += timedelta(seconds=seconds)

    assert not await webhook_service.deliver_next(receiver.http, now + timedelta(days=1))
    delivery = (await get_deliveries(session))[0]
    assert (delivery.status, delivery.attempts) == (DeliveryStatus.FAILED, 11)
    assert delivery.last_error == "HTTP 500"
