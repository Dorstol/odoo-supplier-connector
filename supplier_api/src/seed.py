"""Fill the supplier's database: 40 parts and one client.

Safe to run again: existing parts keep their price and stock.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

from beartype import beartype
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import engine, session_factory
from src.modules.clients.repository import ClientRepository
from src.modules.clients.service import ClientService
from src.modules.products.models import Product
from src.modules.products.repository import ProductRepository
from src.modules.products.service import ProductService

# name, price, stock, lead time in days
PARTS: list[tuple[str, str, int, int]] = [
    ("Front brake pads, VW Golf VII / Skoda Octavia III", "38.50", 24, 3),
    ("Rear brake pads, VW Golf VII / Skoda Octavia III", "29.90", 31, 3),
    ("Front brake disc 288 mm, VW Golf VII", "46.00", 18, 3),
    ("Rear brake disc 272 mm, VW Golf VII", "39.40", 16, 3),
    ("Front brake pads, Toyota Camry XV50", "41.20", 22, 4),
    ("Rear brake pads, Toyota Camry XV50", "33.80", 19, 4),
    ("Front brake pads, Ford Focus III", "35.60", 27, 2),
    ("Front brake disc 300 mm, Ford Focus III", "52.30", 12, 2),
    ("Brake fluid DOT 4, 1 L", "7.90", 140, 1),
    ("Parking brake shoes, Toyota RAV4", "24.70", 9, 4),
    ("Oil filter, VW 1.4 TSI", "6.40", 120, 1),
    ("Oil filter, Toyota 2.5", "7.10", 96, 1),
    ("Oil filter, Ford 1.6 EcoBoost", "6.80", 88, 1),
    ("Air filter, VW Golf VII", "12.50", 64, 1),
    ("Air filter, Toyota Camry XV50", "13.90", 52, 1),
    ("Cabin filter with carbon, VW Golf VII", "14.20", 73, 1),
    ("Cabin filter with carbon, Ford Focus III", "13.60", 58, 1),
    ("Fuel filter, VW 2.0 TDI", "21.30", 34, 2),
    ("Engine oil 5W-30, 5 L", "39.00", 85, 1),
    ("Engine oil 0W-20, 5 L", "44.50", 70, 1),
    ("Timing belt kit, VW 1.6 TDI", "118.00", 7, 5),
    ("Timing chain kit, Ford 2.0 Duratec", "134.50", 5, 6),
    ("Water pump, VW 1.4 TSI", "72.40", 11, 4),
    ("Accessory belt 6PK1070", "15.80", 46, 2),
    ("Belt tensioner, Toyota 2.5", "58.90", 8, 5),
    ("Spark plug, iridium", "11.20", 160, 1),
    ("Ignition coil, VW 1.4 TSI", "36.70", 26, 2),
    ("Battery 12 V 70 Ah", "112.00", 14, 2),
    ("Alternator 140 A, Ford Focus III", "214.00", 3, 7),
    ("Starter motor, VW 1.6 TDI", "187.00", 4, 7),
    ("Front shock absorber, VW Golf VII", "84.30", 10, 4),
    ("Rear shock absorber, VW Golf VII", "61.50", 12, 4),
    ("Front shock absorber, Toyota Camry XV50", "96.80", 6, 5),
    ("Stabilizer link, Ford Focus III", "16.90", 40, 2),
    ("Lower control arm, left, VW Golf VII", "78.20", 9, 4),
    ("Tie rod end, Toyota Camry XV50", "22.60", 28, 3),
    ("Front wheel bearing kit, VW Golf VII", "64.00", 13, 3),
    ("Clutch kit, Ford Focus III 1.6", "168.00", 4, 6),
    ("Wiper blades 650 + 450 mm, pair", "23.40", 55, 1),
    ("Headlight bulb H7, pair", "18.60", 90, 1),
]


@beartype
def make_ean(number: int) -> str:
    """EAN-13 from the range reserved for internal use, so it can't match a real product."""
    digits = f"29{number:010d}"
    total = sum(int(digit) * (3 if index % 2 else 1) for index, digit in enumerate(digits))
    return f"{digits}{-total % 10}"


@beartype
async def seed(session: AsyncSession) -> None:
    await ClientService(ClientRepository(session)).save(
        name="Northgate Auto Parts",
        api_key=settings.supplier_api_key,
        webhook_url=settings.supplier_webhook_url,
        webhook_secret=settings.supplier_webhook_secret,
    )
    await ProductService(ProductRepository(session)).add_missing(
        [
            Product(
                sku=f"MPS-{number}",
                ean=make_ean(number),
                name=name,
                price=Decimal(price),
                currency="USD",
                stock=stock,
                lead_time_days=lead_time_days,
            )
            for number, (name, price, stock, lead_time_days) in enumerate(PARTS, start=1001)
        ]
    )


async def main() -> None:
    async with session_factory() as session, session.begin():
        await seed(session)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
