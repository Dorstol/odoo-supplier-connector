# Supplier Connector for Odoo 19

Purchase orders go from Odoo to the supplier's API by themselves. Prices, stock, confirmed quantities and
tracking numbers come back. If the supplier is down, orders wait and go out later: none is lost, none is
placed twice.

[![CI](https://github.com/Dorstol/odoo-supplier-connector/actions/workflows/ci.yml/badge.svg)](https://github.com/Dorstol/odoo-supplier-connector/actions/workflows/ci.yml)
![Odoo 19.0](https://img.shields.io/badge/Odoo-19.0%20Community-714B67)
![FastAPI](https://img.shields.io/badge/FastAPI-Python%203.12-009688)
![License: LGPL-3](https://img.shields.io/badge/license-LGPL--3-blue)

![An order for 10 brake pads: the supplier confirms 8, the buyer accepts](docs/images/demo.gif)

**[Watch the 2-minute walkthrough on YouTube](https://youtu.be/tEQDpw9KgYo)**

This is a demo project. The supplier is fictional: a FastAPI service in this repository plays its side, with
its own database, stock and worker, so the integration runs against a real HTTP API.

| Part | What it is |
|---|---|
| `odoo/addons/supplier_connector` | The Odoo module |
| `odoo/addons/supplier_connector_demo` | A made-up company connected to the demo supplier |
| `supplier_api` | The supplier: catalog, orders, signed webhooks |

## What it does

- **Catalog.** Every 30 minutes Odoo reads what changed at the supplier and updates vendor prices, lead times
  and stock. Products are matched by vendor code, then by barcode. Missing ones can be created. Quantity
  discounts and dated prices entered by people stay as they are. **Sync Now** reads the whole catalog again.
- **Orders.** Confirming a purchase order queues it for the supplier. The buyer never waits for the supplier's
  server. An order the supplier can't take (no vendor code, half a piece, another currency) is refused on
  confirmation, with the reason.
- **Answers.** The order shows what the supplier confirmed next to what was ordered. If they differ, the buyer
  gets a task, and one click accepts the changes: quantities, prices and the receipt follow. The delivery date
  and the tracking number appear on the order and on the receipt.
- **Cancelling.** Cancelling in Odoo cancels at the supplier. If the goods are already shipped, the buyer is told.
- **Journal.** Everything sent and received, with errors, attempts and a Retry button.

## How it works

```mermaid
flowchart LR
    subgraph Odoo
        PO[Purchase order] -- same transaction --> Q[(Queue and journal)]
        WH[Webhook] -- saved, then answered --> Q
        Q --> CRON[Scheduled action]
        CRON -- updates --> PO
    end
    subgraph Supplier
        API[FastAPI] --> DB[(Orders, stock)]
        DB --> W[Worker]
    end
    CRON -- "POST /orders with a UUID" --> API
    W -- signed event --> WH
    CRON -- "GET /orders, hourly" --> API
```

- **The message is saved together with the confirmation.** One transaction: there is no confirmed order without
  a message, and no message about an order that was rolled back.
- **Every order has a UUID,** made when it is confirmed. Odoo sends the same UUID on every attempt, and the
  supplier returns the existing order instead of creating another.
- **Every answer is the whole order with a version number,** whether it comes from a request, a webhook or the
  hourly check. Odoo applies it only if the version is newer, so order and repetition don't matter.
- **Errors are temporary or final.** No connection, a timeout, 429 and 5xx are retried after 1, 2, 5, 15, 30, 60,
  120, 240 and 480 minutes. Other errors need a person, so the buyer gets a task at once.
- **Webhooks are signed** with HMAC-SHA256 over the timestamp and the body, and refused when older than 5 minutes.

## What happens when...

| | Result | Test |
|---|---|---|
| the supplier is down | The order is confirmed in Odoo, waits and is sent later, once | `test_order_confirmed_during_outage_arrives_once` (end to end) |
| the supplier saved the order, but its answer got lost | Odoo repeats the request, the supplier still has one order | `test_lost_response_leaves_one_order` (end to end) |
| the buyer cancels and orders again, but the supplier has already shipped | No second order: the purchase order follows the shipped one | `test_refused_cancellation_stops_second_order` |
| Odoo stops in the middle of a request, and then the order is cancelled | The order is cancelled at the supplier too, in case it got there | `test_cancel_after_crash_during_request_reaches_supplier` |
| the buyer edits the order between attempts | The supplier's version counts, and the order shows the difference | `test_409_on_send_applies_supplier_version` |
| the same webhook comes twice | It is applied once | `test_repeated_event_returns_200_once` |
| "shipped" comes before "confirmed" | The order ends as shipped | `test_events_out_of_order_end_as_shipped` |
| a webhook never comes | The hourly check asks the supplier | `test_hourly_check_updates_only_stale_open_orders` |
| two customers order the last item | One gets it, the other is rejected | `test_two_orders_for_last_item_confirm_one` |
| the buyer orders 2 dozen, the supplier counts pieces | 24 are ordered. If 20 are confirmed, the accepted line says 20 pieces, not 1.67 dozen | `test_order_in_dozens_is_sent_in_vendor_units`, `test_accept_part_of_a_dozen_switches_to_supplier_unit` |
| goods arrive before the buyer accepts the changes | Accepting closes the rest of the receipt | `test_accept_after_partial_receipt` |
| the production database is copied for testing | `odoo neutralize` archives the connections: no orders go out from the copy | `test_neutralize_deactivates_connections` |

## Screenshots

| | |
|---|---|
| ![Order with a shortage](docs/images/order-shortage.png) | ![Shipped order](docs/images/order-shipped.png) |
| The supplier has 8 of 10: a warning, a task and one button | Shipped, with the supplier's number and the tracking number |
| ![Order during an outage](docs/images/order-waiting.png) | ![Journal](docs/images/journal.png) |
| The supplier is down: the order waits for the next attempt | Everything sent and received |
| ![Connection](docs/images/connection.png) | ![Vendor prices](docs/images/vendor-prices.png) |
| The connection; only administrators can read the keys | Vendor prices, lead times and stock from the supplier |

## Quick start

Requires Docker and `make`.

```bash
cp .env.example .env   # development keys, fine as they are
make demo              # about a minute
```

Open http://localhost:8073 and log in as `admin` / `admin` or as a buyer, `buyer` / `buyer`. The supplier's API
is documented at http://localhost:8074/docs, and for language models at http://localhost:8074/llms.txt.

1. As `admin`: Purchase › Configuration › Supplier Connections › Meridian API › **Sync Now**. 40 parts appear in
   Configuration › Vendor Pricelists.
2. Someone else buys brake pads, and 8 are left:
   ```bash
   curl -X PATCH http://localhost:8074/api/v1/admin/products/MPS-1001 \
     -H "X-Admin-Key: meridian-admin-dev-key" -H "Content-Type: application/json" -d '{"stock": 8}'
   ```
3. Order 10 of `MPS-1001` from Meridian Parts Supply and confirm. Reload after 10 seconds: 8 are confirmed. Press
   **Accept Supplier Changes**. Half a minute later the order is shipped.
4. Stop the supplier with `docker compose stop supplier-api` and confirm another order: it waits. Start it with
   `docker compose start supplier-api` and press **Retry**, or wait a minute or two.

| Command | What it does |
|---|---|
| `make demo` | Recreate both databases with demo data and start everything (drops existing data) |
| `make up`, `make down`, `make logs` | Start, stop, follow the logs |
| `make test` | Odoo tests in throwaway databases |
| `make test-api` | Supplier API tests (needs `uv`) |
| `make e2e` | Both systems together, with an outage and a lost answer (needs `uv`) |
| `make lint` | Ruff, mypy, pyright and the English-only check (needs `uv`) |
| `make pot` | Regenerate the translation template (after `make test`) |
| `make screenshots`, `make video`, `make gif` | Record the pictures again (need `uv`, Chrome and ffmpeg) |
| `make shell` | Odoo Python shell on the demo database |
| `make reset` | Stop everything and delete all volumes |

## Connecting a real supplier

`api_client.py` is the only file that knows the supplier's API: about 80 lines and four calls (`get_products`,
`create_order`, `get_order`, `cancel_order`). Replace it, return the same fields, and the queue, the retries and
the screens stay as they are.

What to ask the supplier for:

- A key of yours stored with the order, so that a repeated request can be recognized. Without it, look the order
  up by your reference before sending again.
- A version or a change time on the order. Without webhooks the hourly check is enough; make it run more often.

Going live:

- Serve Odoo over HTTPS, and give the supplier the Webhook URL from the connection form. It is built from the
  `web.base.url` system parameter.
- With several databases on one server, set `dbfilter`: a webhook carries no session, so Odoo must be able to
  tell the database from the address.
- The queue runs in Odoo's scheduled actions, so `max_cron_threads` must be above 0.

## Tests

- **Odoo module, over 100 tests:** queue and retries, catalog rules, differences and receipts, cancelling, access
  rights, the webhook through real HTTP. The supplier is played in memory.
- **Supplier API, over 40 tests** on PostgreSQL, including the same order sent twice at once.
- **End to end, 3 tests:** both systems in Docker and nothing mocked. One test stops the supplier's container,
  another puts a proxy in between that loses the answer after the order is saved.

[GitHub Actions](.github/workflows/ci.yml) runs all of them on every push.

The interface is in English, with Russian, Ukrainian, Spanish and Portuguese translations.

## Not included

- Changing an order the supplier already has: cancel it and order again.
- Several shipments per order, ship-to addresses and supplier invoices.
- Price tiers from the supplier, or several currencies for one supplier.
- EDI formats and ready-made adapters for particular suppliers.

## License

[LGPL-3](LICENSE).
