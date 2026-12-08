"""Odoo and the supplier API together in Docker, with nothing mocked. Run with `make e2e`."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

ODOO_URL = f"http://localhost:{os.environ['ODOO_PORT']}"
SUPPLIER_URL = f"http://localhost:{os.environ['SUPPLIER_API_PORT']}/api/v1"
COMPOSE = os.environ["E2E_COMPOSE"].split()
# The first automatic retry comes after a minute, and Odoo looks for due work once a minute.
RETRY_TIMEOUT = 180

MAKE_API_KEY = """
from datetime import datetime, timedelta
admin = env.ref("base.user_admin")
key = env["res.users.apikeys"].with_user(admin)._generate("rpc", "e2e", datetime.now() + timedelta(days=1))
env.cr.commit()
print("KEY=" + key)
"""
ODOO_SHELL = (
    "odoo shell -c /etc/odoo/odoo.conf -d connector --no-http "
    '--db_host "$HOST" --db_user "$USER" --db_password "$PASSWORD"'
)


def compose(*args: str, stdin: str | None = None) -> str:
    return subprocess.run([*COMPOSE, *args], input=stdin, text=True, check=True, stdout=subprocess.PIPE).stdout


def wait_for[T](what: str, check: Callable[[], T], timeout: float = 60) -> T:
    deadline = time.monotonic() + timeout
    while not (result := check()):
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        time.sleep(0.5)
    return result


class Odoo:
    """Odoo's JSON-2 API."""

    def __init__(self, api_key: str) -> None:
        self.http = httpx.Client(base_url=ODOO_URL, headers={"Authorization": f"bearer {api_key}"}, timeout=30)

    # The answer is whatever the called method returns.
    def call(self, model: str, method: str, **params: Any) -> Any:
        response = self.http.post(f"/json/2/{model}/{method}", json=params)
        assert response.is_success, response.text
        return response.json()

    def confirm_order(self, quantity: int) -> int:
        [vendor] = self.call("res.partner", "search", domain=[["name", "=", "Meridian Parts Supply"]])
        [line] = self.call(
            "product.supplierinfo",
            "search_read",
            domain=[["product_code", "=", "MPS-1011"]],
            fields=["product_tmpl_id"],
        )
        [product] = self.call(
            "product.product", "search", domain=[["product_tmpl_id", "=", line["product_tmpl_id"][0]]]
        )
        order_line = [[0, 0, {"product_id": product, "product_qty": quantity}]]
        [order_id] = self.call("purchase.order", "create", vals_list=[{"partner_id": vendor, "order_line": order_line}])
        self.call("purchase.order", "button_confirm", ids=[order_id])
        return order_id

    def read_order(self, order_id: int) -> dict[str, Any]:
        fields = ["name", "state", "supplier_status", "supplier_info", "supplier_tracking_number"]
        [order] = self.call("purchase.order", "read", ids=[order_id], fields=fields)
        return order

    def wait_for_status(self, order_id: int, *statuses: str, timeout: float = 60) -> dict[str, Any]:
        def check() -> dict[str, Any] | None:
            order = self.read_order(order_id)
            return order if order["supplier_status"] in statuses else None

        return wait_for(f"status {' or '.join(statuses)}", check, timeout)

    def wait_for_failed_attempt(self, order_id: int) -> dict[str, Any]:
        def check() -> dict[str, Any] | None:
            order = self.read_order(order_id)
            return order if "Could not connect" in (order["supplier_info"] or "") else None

        return wait_for("a failed attempt", check)


def get_supplier_orders(reference: str) -> list[dict[str, Any]]:
    response = httpx.get(
        f"{SUPPLIER_URL}/orders", params={"limit": 200}, headers={"X-API-Key": os.environ["SUPPLIER_API_KEY"]}
    )
    response.raise_for_status()
    return [order for order in response.json()["items"] if order["client_reference"] == reference]


@pytest.fixture(scope="session")
def odoo() -> Odoo:
    output = compose("exec", "-T", "odoo", "sh", "-c", ODOO_SHELL, stdin=MAKE_API_KEY)
    odoo = Odoo(output.split("KEY=")[1].split()[0])
    connections = odoo.call("supplier.connection", "search", domain=[])
    odoo.call("supplier.connection", "action_sync_catalog", ids=connections)
    wait_for("the catalog", lambda: odoo.call("product.supplierinfo", "search_count", domain=[]) == 40)
    return odoo


@pytest.fixture
def through_lossy_proxy(odoo: Odoo) -> Iterator[None]:
    connections = odoo.call("supplier.connection", "search", domain=[])
    odoo.call("supplier.connection", "write", ids=connections, vals={"base_url": "http://lossy-proxy:8000"})
    yield
    odoo.call("supplier.connection", "write", ids=connections, vals={"base_url": "http://supplier-api:8000"})


def test_order_reaches_shipped(odoo: Odoo) -> None:
    order_id = odoo.confirm_order(5)
    order = odoo.wait_for_status(order_id, "shipped")
    assert order["supplier_tracking_number"]
    # The hourly check can't have run yet, so the status came by webhook.
    domain = [["order_id", "=", order_id], ["kind", "=", "webhook"], ["state", "=", "done"]]
    assert odoo.call("supplier.message", "search_count", domain=domain)


def test_order_confirmed_during_outage_arrives_once(odoo: Odoo) -> None:
    compose("stop", "supplier-api")
    try:
        order_id = odoo.confirm_order(3)
        order = odoo.wait_for_failed_attempt(order_id)
        assert (order["state"], order["supplier_status"]) == ("purchase", "queued")
    finally:
        compose("up", "-d", "--wait", "supplier-api")
    odoo.wait_for_status(order_id, "shipped", timeout=RETRY_TIMEOUT)
    assert len(get_supplier_orders(order["name"])) == 1


def test_lost_response_leaves_one_order(odoo: Odoo, through_lossy_proxy: None) -> None:
    # Without the worker there are no webhooks: only a repeated request can tell Odoo that the order was saved.
    compose("stop", "supplier-worker")
    try:
        order_id = odoo.confirm_order(2)
        order = odoo.wait_for_failed_attempt(order_id)
        assert len(get_supplier_orders(order["name"])) == 1
        odoo.call("purchase.order", "action_retry_supplier", ids=[order_id])
        odoo.wait_for_status(order_id, "received")
    finally:
        compose("start", "supplier-worker")
    odoo.wait_for_status(order_id, "shipped")
    assert len(get_supplier_orders(order["name"])) == 1
