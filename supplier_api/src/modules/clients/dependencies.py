from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Security

from src.core.database import SessionDep
from src.core.security import client_key_header
from src.modules.clients.models import Client
from src.modules.clients.repository import ClientRepository
from src.modules.clients.service import ClientService


async def get_client_service(session: SessionDep) -> ClientService:
    return ClientService(ClientRepository(session))


async def require_client(
    service: Annotated[ClientService, Depends(get_client_service)],
    api_key: Annotated[str | None, Security(client_key_header)],
) -> Client:
    return await service.authenticate(api_key or "")


CurrentClient = Annotated[Client, Depends(require_client)]
