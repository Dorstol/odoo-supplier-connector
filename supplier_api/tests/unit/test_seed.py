from __future__ import annotations

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.seed import seed


async def test_seed_twice_keeps_40_products(
    session: AsyncSession, anonymous: httpx.AsyncClient
) -> None:
    await seed(session)
    await seed(session)

    page = await anonymous.get("/api/v1/products", headers={"X-API-Key": settings.supplier_api_key})

    assert page.json()["total"] == 40
