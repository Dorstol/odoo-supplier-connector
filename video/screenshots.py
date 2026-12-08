# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx", "playwright"]
# ///
"""Save the README screenshots while orders go through the real supplier API. Run on a fresh demo (`make demo`)."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import httpx
from playwright.async_api import Browser, Page, async_playwright

BASE_URL = "http://localhost:8073"
SUPPLIER_URL = "http://localhost:8074/api/v1"
VIEWPORT = {"width": 1440, "height": 900}
OUTPUT = Path(__file__).resolve().parent.parent / "docs" / "images"


async def rpc(page: Page, model: str, method: str, *args: object) -> object:
    return await page.evaluate(
        """async ([model, method, args]) => {
            const response = await fetch(`/web/dataset/call_kw/${model}/${method}`, {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({jsonrpc: "2.0", method: "call", params: {model, method, args, kwargs: {}}}),
            });
            const body = await response.json();
            if (body.error) throw new Error(JSON.stringify(body.error));
            return body.result;
        }""",
        [model, method, list(args)],
    )


async def log_in(browser: Browser, user: str) -> Page:
    context = await browser.new_context(viewport=VIEWPORT, locale="en-US", timezone_id="America/Chicago")
    page = await context.new_page()
    await page.goto(f"{BASE_URL}/web/login")
    await page.fill("input[name=login]", user)
    await page.fill("input[name=password]", user)
    await page.click("button[type=submit]")
    await page.wait_for_url("**/odoo**")
    return page


async def save(page: Page, name: str) -> None:
    # Odoo keeps a long-polling request open, so "networkidle" never comes.
    await page.locator(".o_view_controller").first.wait_for()
    await page.mouse.move(0, 0)
    await page.wait_for_timeout(1500)
    await page.screenshot(path=OUTPUT / f"{name}.png")


async def order(page: Page, *lines: tuple[str, int]) -> int:
    [vendor] = await rpc(page, "res.partner", "search", [["name", "=", "Meridian Parts Supply"]])
    order_line = []
    for sku, quantity in lines:
        [product] = await rpc(page, "product.product", "search", [["seller_ids.product_code", "=", sku]])
        order_line.append([0, 0, {"product_id": product, "product_qty": quantity}])
    order_id = await rpc(page, "purchase.order", "create", {"partner_id": vendor, "order_line": order_line})
    await rpc(page, "purchase.order", "button_confirm", [order_id])
    return order_id


async def wait_for(page: Page, order_id: int, field: str, text: str) -> None:
    for _ in range(90):
        [values] = await rpc(page, "purchase.order", "read", [order_id], [field])
        if text in (values[field] or ""):
            return
        await asyncio.sleep(1)
    raise TimeoutError(f"{field} is not {text}")


async def main() -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        admin = await log_in(browser, "admin")
        await admin.goto(f"{BASE_URL}/odoo/action-supplier_connector.supplier_connection_action")
        await admin.locator(".o_data_row .o_data_cell[name=name]").click()
        await admin.get_by_role("button", name="Sync Now").click()
        while await rpc(admin, "product.supplierinfo", "search_count", []) < 40:
            await asyncio.sleep(1)
        # Let the "sync started" notification close.
        await admin.wait_for_timeout(5000)
        await admin.reload()
        await save(admin, "connection")

        buyer = await log_in(browser, "buyer")
        await buyer.goto(f"{BASE_URL}/odoo/purchase")
        await buyer.locator(".o_menu_sections button", has_text="Products").wait_for()
        await buyer.goto(f"{BASE_URL}/odoo/action-product.product_supplierinfo_type_action")
        await save(buyer, "vendor-prices")

        headers = {"X-Admin-Key": "meridian-admin-dev-key"}
        httpx.patch(f"{SUPPLIER_URL}/admin/products/MPS-1001", headers=headers, json={"stock": 8}).raise_for_status()
        short = await order(buyer, ("MPS-1001", 10), ("MPS-1011", 20))
        await wait_for(buyer, short, "supplier_status", "confirmed")
        await buyer.goto(f"{BASE_URL}/odoo/purchase/{short}")
        await save(buyer, "order-shortage")
        await rpc(buyer, "purchase.order", "action_accept_supplier_changes", [short])
        await wait_for(buyer, short, "supplier_status", "shipped")
        await buyer.reload()
        await save(buyer, "order-shipped")

        subprocess.run(["docker", "compose", "--progress", "quiet", "stop", "supplier-api"], check=True)
        try:
            waiting = await order(buyer, ("MPS-1019", 12))
            await wait_for(buyer, waiting, "supplier_info", "Could not connect")
            await buyer.goto(f"{BASE_URL}/odoo/purchase/{waiting}")
            await save(buyer, "order-waiting")
            await buyer.goto(f"{BASE_URL}/odoo/action-supplier_connector.supplier_message_action")
            await save(buyer, "journal")
        finally:
            subprocess.run(["docker", "compose", "--progress", "quiet", "start", "supplier-api"], check=True)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
