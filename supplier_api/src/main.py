from __future__ import annotations

from beartype import beartype
from fastapi import APIRouter, FastAPI

from src.core.exceptions import add_exception_handlers
from src.modules.orders.router import router as orders_router
from src.modules.products.router import admin_router as products_admin_router
from src.modules.products.router import router as products_router


async def health() -> dict[str, str]:
    return {"status": "ok"}


@beartype
def create_app() -> FastAPI:
    app = FastAPI(
        title="Meridian Parts Supply API",
        version="1.0.0",
        description="Demo supplier for the Odoo Supplier Connector. The company is fictional.",
    )
    add_exception_handlers(app)
    api = APIRouter(prefix="/api/v1")
    api.include_router(products_router)
    api.include_router(orders_router)
    api.include_router(products_admin_router)
    app.include_router(api)
    app.add_api_route("/health", health, methods=["GET"], tags=["service"], summary="Health check")
    return app


app = create_app()
