# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx", "playwright"]
# ///
"""Record the walkthrough: catalog sync → order → shortage → shipping → supplier outage → recovery.

Nothing is staged: the script changes stock through the supplier's admin API, and stops and starts its container.
Run against a fresh demo (`make demo`). Needs Google Chrome and ffmpeg.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import math
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from playwright.async_api import CDPSession, Locator, Page, async_playwright

BASE_URL = "http://localhost:8073"
LOGIN = "admin"
PASSWORD = "admin"
VIEWPORT = {"width": 1280, "height": 720}
# 1920x1080 frames, with the UI large enough to read on a phone.
SCALE = 1.5
FPS = 30
OUTPUT = Path(__file__).with_name("odoo-supplier-connector-demo.mp4")

SUPPLIER_URL = "http://localhost:8074/api/v1"
VENDOR = "Meridian Parts Supply"
PADS_SKU = "MPS-1001"

OVERLAY_JS = r"""
(() => {
  if (window.demo) return;
  const CSS = `
    #demo-cursor { position: fixed; left: 0; top: 0; width: 28px; height: 28px; z-index: 2147483647;
      pointer-events: none; transform: translate(-200px, -200px); }
    #demo-cursor svg { width: 28px; height: 28px; filter: drop-shadow(0 2px 3px rgba(0, 0, 0, .4)); }
    .demo-ripple { position: fixed; width: 46px; height: 46px; margin: -23px 0 0 -23px; border-radius: 50%;
      border: 3px solid #f97316; z-index: 2147483646; pointer-events: none;
      animation: demo-ripple .55s ease-out forwards; }
    @keyframes demo-ripple { from { transform: scale(.3); opacity: 1; } to { transform: scale(1.5); opacity: 0; } }
    #demo-caption { position: fixed; left: 50%; bottom: 26px; max-width: 86vw; display: none;
      align-items: center; gap: 16px; padding: 12px 24px 12px 12px; border-radius: 16px;
      background: rgba(15, 23, 42, .93); color: #fff; box-shadow: 0 12px 32px rgba(15, 23, 42, .35);
      font: 600 21px/1.3 system-ui, -apple-system, sans-serif; z-index: 2147483645; pointer-events: none;
      transform: translateX(-50%); }
    #demo-caption.on { display: flex; animation: demo-in .4s ease-out both; }
    @keyframes demo-in { from { opacity: 0; transform: translate(-50%, 16px); } to { opacity: 1; transform: translate(-50%, 0); } }
    #demo-caption .step { flex: none; min-width: 40px; height: 40px; padding: 0 10px; border-radius: 11px;
      display: grid; place-items: center; background: #f97316; color: #0f172a; font-weight: 800; }
    #demo-caption small { display: block; margin-top: 2px; font-weight: 400; font-size: 16px; color: #cbd5e1; }
    #demo-card { position: fixed; inset: 0; z-index: 2147483646; display: none; place-content: center; gap: 26px;
      padding: 0 8vw; text-align: center; color: #fff; pointer-events: none;
      font-family: system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at 20% 15%, #1e3a5f 0, transparent 55%),
                  radial-gradient(circle at 85% 90%, #7c2d12 0, transparent 50%), #0f172a; }
    #demo-card.on { display: grid; animation: demo-fade .5s ease-out both; }
    #demo-panel { position: fixed; inset: 0; z-index: 2147483644; display: none; place-content: center;
      padding-bottom: 60px; background: rgba(15, 23, 42, .6); pointer-events: none; }
    #demo-panel.on { display: grid; animation: demo-fade .35s ease-out both; }
    #demo-panel div { width: 760px; padding: 26px 32px 30px; border-radius: 16px; background: #0f172a; color: #e2e8f0;
      box-shadow: 0 30px 80px rgba(0, 0, 0, .45); font: 500 20px/1.5 ui-monospace, Menlo, monospace;
      animation: demo-rise .55s cubic-bezier(.2, .8, .2, 1) both; }
    #demo-panel h2 { margin: 0 0 2px; color: #fff; font: 700 24px/1.3 system-ui, -apple-system, sans-serif; }
    #demo-panel code { color: #f97316; font: inherit; font-size: 17px; }
    #demo-panel table { width: 100%; margin-top: 16px; border-collapse: collapse; }
    #demo-panel td { padding: 9px 0; border-top: 1px solid rgba(255, 255, 255, .14); }
    @keyframes demo-rise { from { opacity: 0; transform: translateY(48px) scale(.97); } to { opacity: 1; transform: none; } }
    @keyframes demo-fade { from { opacity: 0; } to { opacity: 1; } }
    #demo-card h1 { margin: 0; color: #fff; font-size: 56px; font-weight: 800; letter-spacing: -.02em; }
    #demo-card h1 em { font-style: normal; color: #f97316; }
    #demo-card p { margin: 0; font-size: 24px; color: #cbd5e1; }
    #demo-card ol { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px; margin: 8px 0 0;
      padding: 0; list-style: none; }
    #demo-card li { padding: 10px 18px; border: 1px solid rgba(255, 255, 255, .18); border-radius: 999px;
      background: rgba(255, 255, 255, .06); font-size: 19px; font-weight: 600; }
    #demo-card li::before { content: counter(list-item) "  "; color: #f97316; font-weight: 800; }
  `;
  const ARROW = '<svg viewBox="0 0 24 24"><path d="M4 2.5l15.5 10-7 1.5 4.2 7.3-2.9 1.6-4.1-7.4L4 20.5z" '
    + 'fill="#fff" stroke="#0f172a" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  const make = (tag, id) => { const node = document.createElement(tag); node.id = id; return node; };
  let cursor, caption, card, panel;
  function install() {
    if (cursor) return;
    const style = document.createElement('style');
    style.textContent = CSS;
    cursor = make('div', 'demo-cursor');
    cursor.innerHTML = ARROW;
    caption = make('div', 'demo-caption');
    card = make('div', 'demo-card');
    panel = make('div', 'demo-panel');
    // Attached to <html>, so that the web client re-rendering <body> can't remove them.
    document.documentElement.append(style, cursor, caption, card, panel);
    document.addEventListener('mousemove', (e) => demo.cursor(e.clientX, e.clientY), true);
  }
  const text = (tag, value) => { const node = document.createElement(tag); node.textContent = value; return node; };
  window.demo = {
    cursor(x, y) { install(); cursor.style.transform = `translate(${x - 4}px, ${y - 3}px)`; },
    ripple(x, y) {
      install();
      const ring = document.createElement('div');
      ring.className = 'demo-ripple';
      ring.style.left = `${x}px`;
      ring.style.top = `${y}px`;
      document.documentElement.append(ring);
      setTimeout(() => ring.remove(), 700);
    },
    caption(step, title, sub) {
      install();
      caption.classList.remove('on');
      caption.replaceChildren();
      if (!title) return;
      const body = text('div', title);
      if (sub) body.append(text('small', sub));
      caption.append(text('div', step), body);
      caption.firstChild.className = 'step';
      void caption.offsetWidth;
      caption.classList.add('on');
    },
    card(title, sub, steps) {
      install();
      cursor.style.visibility = title ? 'hidden' : '';
      card.replaceChildren();
      if (!title) { card.classList.remove('on'); return; }
      const heading = document.createElement('h1');
      heading.innerHTML = title;
      card.append(heading, text('p', sub));
      if (steps.length) {
        const list = document.createElement('ol');
        list.append(...steps.map((step) => text('li', step)));
        card.append(list);
      }
      card.classList.add('on');
    },
    panel(title, request, rows) {
      install();
      panel.replaceChildren();
      if (!title) { panel.classList.remove('on'); return; }
      const box = document.createElement('div');
      const table = document.createElement('table');
      for (const row of rows) {
        const line = document.createElement('tr');
        line.append(...row.map((value) => text('td', value)));
        table.append(line);
      }
      box.append(text('h2', title), text('code', request), table);
      panel.append(box);
      panel.classList.add('on');
    },
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', install);
  else install();
})();
"""


class ScreenRecorder:
    """Collects Chrome screencast frames; Chrome only sends one when the page repaints."""

    def __init__(self, page: Page, frames_dir: Path) -> None:
        self.page = page
        self.frames_dir = frames_dir
        self.frames: list[tuple[Path, float]] = []
        self.ended_at = 0.0
        self.cdp: CDPSession | None = None
        self.recording = False

    async def start(self) -> None:
        self.cdp = await self.page.context.new_cdp_session(self.page)
        self.cdp.on("Page.screencastFrame", self._on_frame)
        self.recording = True
        width, height = int(VIEWPORT["width"] * SCALE), int(VIEWPORT["height"] * SCALE)
        await self.cdp.send(
            "Page.startScreencast",
            {
                "format": "jpeg",
                "quality": 92,
                "maxWidth": width,
                "maxHeight": height,
                "everyNthFrame": 1,
            },
        )

    def _on_frame(self, params: dict[str, object]) -> None:
        assert self.cdp
        if not self.recording:
            return
        path = self.frames_dir / f"{len(self.frames):06d}.jpg"
        path.write_bytes(base64.b64decode(str(params["data"])))
        self.frames.append((path, time.time()))
        asyncio.ensure_future(self.cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))

    async def stop(self) -> None:
        assert self.cdp
        self.recording = False
        self.ended_at = time.time()
        await self.cdp.send("Page.stopScreencast")

    def encode(self, output: Path) -> None:
        ends = [ts for _, ts in self.frames[1:]] + [self.ended_at]
        lines = [f"file '{path}'\nduration {end - ts:.4f}" for (path, ts), end in zip(self.frames, ends)]
        # The concat demuxer ignores the duration of the last entry unless the file is repeated.
        lines.append(f"file '{self.frames[-1][0]}'")
        playlist = self.frames_dir / "frames.txt"
        playlist.write_text("\n".join(lines))
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(playlist),
                "-vf",
                f"fps={FPS},format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "slow",
                "-crf",
                "20",
                "-movflags",
                "+faststart",
                str(output),
            ],
            check=True,
        )


class Demo:
    def __init__(self, page: Page) -> None:
        self.page = page
        self.mouse = (VIEWPORT["width"] / 2, VIEWPORT["height"] / 2)
        self.current_caption: tuple[str, str, str] = ("", "", "")

    async def pause(self, seconds: float) -> None:
        await self.page.wait_for_timeout(seconds * 1000)

    async def caption(self, step: str, title: str, sub: str = "", read: float = 2.5) -> None:
        self.current_caption = (step, title, sub)
        await self.page.evaluate("([s, t, u]) => demo.caption(s, t, u)", list(self.current_caption))
        await self.pause(read)

    async def card(self, title: str, sub: str = "", steps: tuple[str, ...] = ()) -> None:
        await self.page.evaluate("([t, s, l]) => demo.card(t, s, l)", [title, sub, list(steps)])

    async def panel(self, title: str, request: str = "", rows: list[list[str]] | None = None) -> None:
        await self.page.evaluate("([t, q, r]) => demo.panel(t, q, r)", [title, request, rows or []])

    async def refresh(self) -> None:
        """Reload the open record without the white flash of a page reload."""
        await self.page.evaluate("odoo.__WOWL_DEBUG__.root.env.services.action.doAction('soft_reload')")
        await self.pause(0.8)

    async def wait_for_status(self, *statuses: str) -> None:
        badge = self.page.locator(".o_form_view .o_field_widget[name=supplier_status]")
        for _ in range(60):
            if (await badge.inner_text()).strip() in statuses:
                return
            await self.pause(0.7)
            await self.refresh()
        raise TimeoutError(f"the order is not {' or '.join(statuses)}")

    async def move_to(self, target: Locator) -> None:
        await target.scroll_into_view_if_needed()
        box = await target.bounding_box()
        assert box, target
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        x0, y0 = self.mouse
        steps = max(14, int(math.dist((x0, y0), (x, y)) / 16))
        for i in range(1, steps + 1):
            t = i / steps
            eased = t * t * (3 - 2 * t)
            await self.page.mouse.move(x0 + (x - x0) * eased, y0 + (y - y0) * eased)
            await asyncio.sleep(0.012)
        self.mouse = (x, y)

    async def click(self, target: Locator, after: float = 0.8) -> None:
        await target.wait_for(state="visible")
        await self.move_to(target)
        await self.pause(0.2)
        await self.page.evaluate("([x, y]) => demo.ripple(x, y)", list(self.mouse))
        await target.click()
        await self.pause(after)

    async def type_into(self, target: Locator, value: str) -> None:
        await self.click(target, after=0.2)
        await self.page.keyboard.type(value, delay=60)
        await self.pause(0.4)

    async def pick(self, target: Locator, query: str, option: str) -> None:
        await self.type_into(target, query)
        await self.pause(0.6)
        await self.click(self.page.locator(".o-autocomplete--dropdown-item", has_text=option).first)

    def field(self, name: str) -> Locator:
        return self.page.locator(f".o_form_view .o_field_widget[name={name}] input").first

    def button(self, name: str) -> Locator:
        """Odoo buttons are named after the method or action they run."""
        return self.page.locator(f".o_form_view button[name='{name}']:visible").first

    def breadcrumb(self, label: str) -> Locator:
        return self.page.locator(".o_breadcrumb .breadcrumb-item a", has_text=label).first

    async def open_menu(self, section: str, item: str) -> None:
        await self.click(self.page.locator(".o_menu_sections button", has_text=section).first, after=0.5)
        await self.click(self.page.locator(".o-dropdown--menu .dropdown-item", has_text=item).first, after=1)

    async def new_order(self, product: str, name: str, quantity: int) -> None:
        page = self.page
        await self.click(page.locator(".o_list_button_add, .o_form_button_create").first, after=1)
        await self.pick(self.field("partner_id"), "Meridian", VENDOR)
        await self.click(page.get_by_role("button", name="Add a product"))
        await self.pick(page.locator(".o_selected_row .o_field_widget[name=product_id] input").first, product, name)
        amount = page.locator(".o_selected_row .o_field_widget[name=product_qty] input").first
        await self.click(amount, after=0.2)
        await amount.press("ControlOrMeta+a")
        await page.keyboard.type(str(quantity), delay=90)
        await self.pause(0.6)
        await self.click(page.locator(".o_form_button_save"), after=1)

    async def rest(self) -> None:
        """Park the cursor on an empty spot: left on a button or a field, it pops up a tooltip."""
        await self.page.mouse.move(900, 207, steps=20)
        self.mouse = (900, 207)


def supplier_request(method: str, path: str, **kwargs: object) -> object:
    """Talk to the supplier directly, with the development keys from .env.example."""
    headers = {"X-API-Key": "northgate-dev-key", "X-Admin-Key": "meridian-admin-dev-key"}
    response = httpx.request(method, f"{SUPPLIER_URL}/{path}", headers=headers, **kwargs)
    response.raise_for_status()
    return response.json()


async def compose(*args: str) -> None:
    process = await asyncio.create_subprocess_exec("docker", "compose", "--progress", "quiet", *args)
    assert await process.wait() == 0, args


async def fit_window(page: Page) -> None:
    """--window-size includes the browser frame; grow the window until the page itself gets VIEWPORT."""
    cdp = await page.context.new_cdp_session(page)
    window = await cdp.send("Browser.getWindowForTarget")
    inner_width, inner_height = await page.evaluate("[innerWidth, innerHeight]")
    bounds = window["bounds"]
    await cdp.send(
        "Browser.setWindowBounds",
        {
            "windowId": window["windowId"],
            "bounds": {
                "width": bounds["width"] + VIEWPORT["width"] - inner_width,
                "height": bounds["height"] + VIEWPORT["height"] - inner_height,
            },
        },
    )
    await cdp.detach()


async def scene_intro(demo: Demo) -> None:
    await demo.card(
        "Purchase orders that <em>reach</em> the supplier",
        "Odoo 19 connected to a supplier's API. A demo project: both companies are made up",
        ("Catalog", "Order", "Shortage", "Shipping", "Outage", "Recovery"),
    )
    await demo.pause(5)
    await demo.card("")
    await demo.pause(0.5)


async def scene_catalog(demo: Demo) -> None:
    page = demo.page
    await demo.caption("1", "Connect the supplier and sync its catalog", "An API address and a key are enough to start")
    await demo.click(demo.button("action_sync_catalog"), after=2.5)
    await demo.caption("1", "40 parts with prices, lead times and stock", "Updated every 30 minutes", read=0.5)
    await demo.open_menu("Configuration", "Vendor Pricelists")
    await page.locator(".o_data_row").first.wait_for()
    await demo.pause(3.5)


async def scene_order(demo: Demo) -> None:
    await demo.caption("2", "Order 10 brake pads", "The line shows what the supplier has: 24", read=0.5)
    await demo.open_menu("Orders", "Requests for Quotation")
    await demo.new_order("Front brake pads, VW", "Front brake pads, VW Golf VII", 10)
    await demo.move_to(demo.page.locator(".o_data_row .o_data_cell[name=supplier_stock]").first)
    await demo.pause(2)
    supplier_request("PATCH", f"admin/products/{PADS_SKU}", json={"stock": 8})
    await demo.caption(
        "2", "Meanwhile another customer buys 16 of them", "8 are left, and Odoo doesn't know yet", read=3
    )
    await demo.click(demo.button("button_confirm"), after=1)
    await demo.caption(
        "3", "Confirmed: the order is on its way", "Odoo sends it by itself, the buyer doesn't wait", read=1
    )
    await demo.rest()


async def scene_shortage(demo: Demo) -> None:
    await demo.wait_for_status("Confirmed")
    await demo.caption("3", "The supplier answers: 8 of 10", "With its order number and delivery date", read=4)
    await demo.click(demo.button("action_accept_supplier_changes"), after=1)
    await demo.caption("3", "One click, and the order and the receipt say 8", read=1)
    await demo.rest()
    await demo.pause(2)


async def scene_shipping(demo: Demo) -> None:
    await demo.wait_for_status("Shipped")
    await demo.caption(
        "4", "Shipped, with a tracking number", "The supplier reports it through a signed webhook", read=3
    )
    await demo.click(demo.button("action_view_picking"), after=1)
    await demo.caption("4", "The warehouse sees it too", "8 pads to receive, the new date and the tracking number")
    await demo.move_to(demo.page.locator(".o_field_widget[name=supplier_tracking_number]").first)
    await demo.pause(2.5)


async def scene_outage(demo: Demo) -> None:
    page = demo.page
    stopping = asyncio.create_task(compose("stop", "supplier-api"))
    await demo.caption("5", "Now the supplier's API goes down", "Its server is really stopped", read=3)
    await demo.open_menu("Orders", "Requests for Quotation")
    await demo.new_order("Oil filter, VW", "Oil filter, VW 1.4 TSI", 20)
    await stopping
    await demo.click(demo.button("button_confirm"), after=1)
    await demo.rest()
    warning = page.locator(".o_form_view .alert", has_text="Could not connect")
    while not await warning.is_visible():
        await demo.pause(0.7)
        await demo.refresh()
    await demo.caption(
        "5", "The order is confirmed and waits its turn", "Odoo tries again by itself: 10 times in 16 hours", read=4
    )
    await demo.click(demo.button("action_view_supplier_messages"), after=1)
    await demo.caption("5", "The journal shows every exchange", "What was sent, when, and what went wrong", read=3.5)


async def scene_recovery(demo: Demo) -> None:
    page = demo.page
    starting = asyncio.create_task(compose("up", "-d", "--wait", "supplier-api"))
    await demo.caption("6", "The supplier is back", "No need to wait for the next attempt: Retry", read=1.5)
    await starting
    await demo.click(page.locator(".o_breadcrumb .breadcrumb-item a, .o_breadcrumb .o_back_button").last, after=1)
    await demo.click(demo.button("action_retry_supplier"), after=0.5)
    await demo.rest()
    await demo.wait_for_status("Received", "Confirmed")
    await demo.pause(1.5)
    orders = supplier_request("GET", "orders")
    rows = [
        [order["number"], order["client_reference"], order["status"], f"{order['lines'][0]['quantity']} pcs ordered"]
        for order in orders["items"]
    ]
    await demo.caption(
        "6", "On the supplier's side: each order exactly once", "Repeated requests never make a second one"
    )
    await demo.panel(f"Orders at {VENDOR}", "GET /api/v1/orders", rows)
    await demo.pause(5.5)
    await demo.panel("")


async def scene_outro(demo: Demo) -> None:
    await demo.caption("", "")
    await demo.card(
        "No lost orders, no <em>duplicates</em>",
        "github.com/Dorstol/odoo-supplier-connector",
    )
    await demo.pause(5)


SCENES: list[Callable[[Demo], Awaitable[None]]] = [
    scene_intro,
    scene_catalog,
    scene_order,
    scene_shortage,
    scene_shipping,
    scene_outage,
    scene_recovery,
    scene_outro,
]


async def record(output: Path, until: int, shots: Path | None) -> None:
    async with async_playwright() as playwright:
        # Emulated scale factors don't reach the screencast, which then captures at 1x; a real one does.
        browser = await playwright.chromium.launch(
            channel="chrome",
            headless=True,
            args=[
                f"--window-size={VIEWPORT['width']},{VIEWPORT['height']}",
                f"--force-device-scale-factor={SCALE}",
            ],
        )
        context = await browser.new_context(no_viewport=True, locale="en-US", timezone_id="America/Chicago")
        await context.add_init_script(OVERLAY_JS)
        page = await context.new_page()
        await fit_window(page)
        await page.goto(f"{BASE_URL}/web/login")
        await page.fill("input[name=login]", LOGIN)
        await page.fill("input[name=password]", PASSWORD)
        await page.click("button[type=submit]")
        await page.wait_for_url("**/odoo**")
        await page.goto(f"{BASE_URL}/odoo/action-supplier_connector.supplier_connection_action")
        await page.locator(".o_data_row .o_data_cell[name=name]").click()
        await page.locator(".o_form_view").wait_for()
        demo = Demo(page)
        with tempfile.TemporaryDirectory() as frames_dir:
            recorder = ScreenRecorder(page, Path(frames_dir))
            await recorder.start()
            starts: list[tuple[str, float]] = []
            for number, scene in enumerate(SCENES[:until]):
                starts.append((scene.__name__, time.time()))
                try:
                    await scene(demo)
                finally:
                    if shots:
                        await page.screenshot(path=shots / f"{number:02d}_{scene.__name__}.png")
            await recorder.stop()
            await browser.close()
            recorder.encode(output)
            # Scene start times in the video, for cutting clips such as the README GIF.
            origin = recorder.frames[0][1]
            for name, started in starts:
                print(f"{max(0.0, started - origin):7.1f}s  {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--until", type=int, default=len(SCENES), help="record only the first N scenes")
    parser.add_argument("--shots", type=Path, help="save a screenshot after each scene into this folder")
    args = parser.parse_args()
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    asyncio.run(record(args.output, args.until, args.shots))
    print(args.output)


if __name__ == "__main__":
    main()
