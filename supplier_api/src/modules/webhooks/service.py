from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta
from uuid import UUID

import httpx
from beartype import beartype

from src.core.schemas import BaseSchema
from src.modules.clients.service import ClientService
from src.modules.webhooks.models import DeliveryStatus, WebhookDelivery
from src.modules.webhooks.repository import WebhookRepository

logger = logging.getLogger(__name__)

RETRY_SECONDS = [10, 30, 60, 120, 240, 240, 240, 240, 240, 240]


@beartype
def sign(secret: str, timestamp: int, body: bytes) -> str:
    """The timestamp is signed too: an old request can't be sent again with a new time."""
    message = f"{timestamp}.".encode() + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


@beartype
class WebhookService:
    def __init__(self, repository: WebhookRepository, clients: ClientService) -> None:
        self.repository = repository
        self.clients = clients

    async def enqueue(self, client_id: UUID, order: BaseSchema, now: datetime) -> None:
        if not (await self.clients.get(client_id)).webhook_url:
            return
        await self.repository.add(
            WebhookDelivery(
                client_id=client_id, payload=order.model_dump(mode="json"), next_attempt_at=now
            )
        )

    async def deliver_next(self, http: httpx.AsyncClient, now: datetime) -> bool:
        """Send the event that has waited longest; False when none is due."""
        delivery = await self.repository.lock_next_due(now)
        if delivery is None:
            return False
        error = await self._send(http, delivery, now)
        delivery.attempts += 1
        delivery.last_error = error
        if error is None:
            delivery.status = DeliveryStatus.DELIVERED
        elif delivery.attempts > len(RETRY_SECONDS):
            delivery.status = DeliveryStatus.FAILED
            logger.error("Webhook %s failed for good: %s", delivery.id, error)
        else:
            delay = RETRY_SECONDS[delivery.attempts - 1]
            delivery.next_attempt_at = now + timedelta(seconds=delay)
            logger.warning("Webhook %s: %s, next attempt in %s s", delivery.id, error, delay)
        await self.repository.add(delivery)
        return True

    async def _send(
        self, http: httpx.AsyncClient, delivery: WebhookDelivery, now: datetime
    ) -> str | None:
        client = await self.clients.get(delivery.client_id)
        event = {
            "event_id": str(delivery.id),
            "type": "order.updated",
            "created_at": delivery.created_at.isoformat(),
            "order": delivery.payload,
        }
        body = json.dumps(event).encode()
        timestamp = int(now.timestamp())
        headers = {
            "Content-Type": "application/json",
            "X-Supplier-Timestamp": str(timestamp),
            "X-Supplier-Signature": sign(client.webhook_secret, timestamp, body),
        }
        try:
            response = await http.post(client.webhook_url, content=body, headers=headers)
        except httpx.HTTPError as error:
            return f"{type(error).__name__}: {error}"
        return None if response.is_success else f"HTTP {response.status_code}"
