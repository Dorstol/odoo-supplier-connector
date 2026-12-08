from __future__ import annotations

import httpx


async def test_health_returns_ok(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
