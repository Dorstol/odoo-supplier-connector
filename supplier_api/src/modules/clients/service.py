from __future__ import annotations

from uuid import UUID

from beartype import beartype

from src.core.security import InvalidApiKey, hash_key
from src.modules.clients.models import Client
from src.modules.clients.repository import ClientRepository


@beartype
class ClientService:
    def __init__(self, repository: ClientRepository) -> None:
        self.repository = repository

    async def authenticate(self, api_key: str) -> Client:
        client = await self.repository.get_by_key_hash(hash_key(api_key))
        if client is None:
            raise InvalidApiKey("Missing or wrong X-API-Key")
        return client

    async def get(self, client_id: UUID) -> Client:
        return await self.repository.get(client_id)

    async def save(
        self, *, name: str, api_key: str, webhook_url: str, webhook_secret: str
    ) -> Client:
        client = await self.repository.get_by_name(name) or Client(name=name)
        client.api_key_hash = hash_key(api_key)
        client.webhook_url = webhook_url
        client.webhook_secret = webhook_secret
        return await self.repository.add(client)
