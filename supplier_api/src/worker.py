"""The supplier's back office: confirms and ships orders, and reports every change by webhook."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import httpx

from src.core.database import session_factory
from src.modules.orders.dependencies import build_order_service
from src.modules.webhooks.dependencies import build_webhook_service

logger = logging.getLogger(__name__)

POLL_SECONDS = 1


async def run_until_idle(step: Callable[[], Awaitable[bool]]) -> None:
    """Repeat the step while it finds work. An error is logged and left for the next round."""
    try:
        while await step():
            pass
    except Exception:
        logger.exception("Worker step failed")


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    async with httpx.AsyncClient(timeout=10) as http:

        async def advance_order() -> bool:
            async with session_factory.begin() as session:
                return await build_order_service(session).advance_next(datetime.now(UTC))

        async def deliver_webhook() -> bool:
            async with session_factory.begin() as session:
                return await build_webhook_service(session).deliver_next(http, datetime.now(UTC))

        while True:
            await run_until_idle(advance_order)
            await run_until_idle(deliver_webhook)
            await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
