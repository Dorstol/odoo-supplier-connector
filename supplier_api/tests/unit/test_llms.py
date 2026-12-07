from __future__ import annotations

import httpx

from src.main import create_app


async def test_llms_txt_lists_every_route(anonymous: httpx.AsyncClient) -> None:
    response = await anonymous.get("/llms.txt")

    assert response.headers["content-type"].startswith("text/plain")
    for path, methods in create_app().openapi()["paths"].items():
        for method in methods:
            assert f"## {method.upper()} {path}" in response.text
    assert "`client_order_id` (uuid, required)" in response.text
    assert "X-Supplier-Signature" in response.text
