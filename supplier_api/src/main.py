from __future__ import annotations

from beartype import beartype
from fastapi import FastAPI


async def health() -> dict[str, str]:
    return {"status": "ok"}


@beartype
def create_app() -> FastAPI:
    app = FastAPI(
        title="Meridian Parts Supply API",
        version="1.0.0",
        description="Demo supplier for the Odoo Supplier Connector. The company is fictional.",
    )
    app.add_api_route("/health", health, methods=["GET"], tags=["service"])
    return app


app = create_app()
