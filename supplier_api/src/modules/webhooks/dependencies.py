from __future__ import annotations

from beartype import beartype
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.clients.repository import ClientRepository
from src.modules.clients.service import ClientService
from src.modules.webhooks.repository import WebhookRepository
from src.modules.webhooks.service import WebhookService


@beartype
def build_webhook_service(session: AsyncSession) -> WebhookService:
    return WebhookService(WebhookRepository(session), ClientService(ClientRepository(session)))
