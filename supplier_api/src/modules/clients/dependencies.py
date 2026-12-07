from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header

from src.core.database import SessionDep
from src.modules.clients.models import Client
from src.modules.clients.repository import ClientRepository
from src.modules.clients.service import ClientService


async def get_client_service(session: SessionDep) -> ClientService:
    return ClientService(ClientRepository(session))


async def require_client(
    service: Annotated[ClientService, Depends(get_client_service)],
    x_api_key: Annotated[str, Header()] = "",
) -> Client:
    return await service.authenticate(x_api_key)


CurrentClient = Annotated[Client, Depends(require_client)]
