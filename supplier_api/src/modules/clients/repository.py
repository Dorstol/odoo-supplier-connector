from __future__ import annotations

from uuid import UUID

from beartype import beartype
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.modules.clients.models import Client


@beartype
class ClientRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, client: Client) -> Client:
        self.session.add(client)
        await self.session.flush()
        return client

    async def get(self, client_id: UUID) -> Client:
        return await self.session.get_one(Client, client_id)

    async def get_by_key_hash(self, api_key_hash: str) -> Client | None:
        return await self.session.scalar(select(Client).where(Client.api_key_hash == api_key_hash))

    async def get_by_name(self, name: str) -> Client | None:
        return await self.session.scalar(select(Client).where(Client.name == name))
