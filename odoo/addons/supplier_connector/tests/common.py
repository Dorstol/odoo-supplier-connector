import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import requests

from odoo.fields import Command
from odoo.tests import TransactionCase

BASE_URL = 'http://supplier.test'
API_KEY = 'test-api-key'


class FakeSupplier:
    """Plays the supplier API in memory, so tests see the real HTTP requests Odoo makes."""

    def __init__(self):
        self.products = []
        self.orders = {}
        self.requests = []
        # What to answer instead of the normal response, first to last: an exception, a status code or raw text.
        self.failures = []
        self.server_time = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
        # Called before each answer; lets a test change something in the middle of a sync.
        self.before_answer = None

    def add_product(self, sku, **values):
        product = {
            'sku': sku,
            'ean': f'29{len(self.products):011d}',
            'name': f'Part {sku}',
            'price': '42.90',
            'currency': 'USD',
            'stock': 25,
            'lead_time_days': 3,
            'updated_at': '2026-12-01T00:00:00+00:00',
            **values,
        }
        self.products.append(product)
        return product

    def change_order(self, key, status, confirmed=None, price=None, **values):
        """Move an order on, like the supplier's worker does. `confirmed` is one quantity per line."""
        order = self.orders[key]
        order.update(status=status, version=order['version'] + 1, **values)
        for line, quantity in zip(order['lines'], confirmed or []):
            line.update(confirmed_quantity=quantity, price=price or '42.90')
        return order

    def sent(self, method, path=''):
        return [request for request in self.requests if request[0] == method and path in request[1]]

    def answer(self, request):
        url = urlsplit(request.url)
        body = json.loads(request.body) if request.body else None
        self.requests.append((request.method, url.path, parse_qs(url.query), body))
        if self.before_answer:
            self.before_answer()
        response = requests.Response()
        response.request, response.url, response.encoding = request, request.url, 'utf-8'
        failure = self.failures.pop(0) if self.failures else None
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, str):
            response.status_code, response._content = 200, failure.encode()
            return response
        if failure:
            status, data = failure, {'detail': {'code': 'TEST', 'message': f'Test error {failure}'}}
        elif request.headers.get('X-API-Key') != API_KEY:
            status, data = 401, {'detail': {'code': 'INVALID_API_KEY', 'message': 'Wrong key'}}
        else:
            status, data = self._route(request.method, url.path, parse_qs(url.query), body)
        response.status_code, response._content = status, json.dumps(data).encode()
        return response

    def _route(self, method, path, query, body):
        parts = path.removeprefix('/api/v1/').split('/')
        if parts == ['products']:
            return self._list_products(query)
        if parts == ['orders'] and method == 'POST':
            return self._create_order(body)
        order = self.orders.get(parts[1])
        if not order:
            return 404, {'detail': {'code': 'ORDER_NOT_FOUND', 'message': 'No order'}}
        if parts[2:] == ['cancel']:
            if order['status'] == 'shipped':
                return 409, {'detail': {'code': 'ORDER_ALREADY_SHIPPED', 'message': 'Already shipped'}}
            if order['status'] not in ('cancelled', 'rejected'):
                self.change_order(parts[1], 'cancelled')
        return 200, order

    def _list_products(self, query):
        limit, offset = int(query['limit'][0]), int(query['offset'][0])
        since = datetime.fromisoformat(query['updated_since'][0]) if 'updated_since' in query else None
        items = [p for p in self.products if not since or datetime.fromisoformat(p['updated_at']) >= since]
        return 200, {
            'items': items[offset : offset + limit],
            'total': len(items),
            'limit': limit,
            'offset': offset,
            'server_time': self.server_time.isoformat(),
        }

    def _create_order(self, body):
        unknown = {line['sku'] for line in body['lines']} - {product['sku'] for product in self.products}
        if unknown:
            return 422, {'detail': {'code': 'UNKNOWN_SKU', 'message': f'Unknown SKU: {", ".join(unknown)}'}}
        key = body['client_order_id']
        if key in self.orders:
            old = [(line['line_ref'], line['sku'], line['quantity']) for line in self.orders[key]['lines']]
            new = [(line['line_ref'], line['sku'], line['quantity']) for line in body['lines']]
            if old != new:
                return 409, {'detail': {'code': 'ORDER_ALREADY_EXISTS', 'message': 'Other lines'}}
            return 200, self.orders[key]
        self.orders[key] = {
            'client_order_id': key,
            'client_reference': body['client_reference'],
            'number': f'SO-{len(self.orders) + 1:06d}',
            'status': 'received',
            'version': 1,
            'expected_date': None,
            'tracking_number': None,
            'lines': [{**line, 'confirmed_quantity': None, 'price': None} for line in body['lines']],
        }
        return 201, self.orders[key]


class SupplierMixin:
    """A vendor with a connection to a FakeSupplier (`self.supplier`)."""

    @classmethod
    def _request_handler(cls, session, request, /, **kw):
        if request.url.startswith(BASE_URL):
            return cls.supplier.answer(request)
        return super()._request_handler(session, request, **kw)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.currency_id = cls.env.ref('base.USD')
        cls.vendor = cls.env['res.partner'].create({'name': 'Meridian', 'is_company': True})
        cls.connection = cls.env['supplier.connection'].create(
            {
                'name': 'Meridian API',
                'partner_id': cls.vendor.id,
                'base_url': BASE_URL,
                'api_key': API_KEY,
                'webhook_secret': 'secret',
            }
        )
        cls.buyer = cls.env['res.users'].create(
            {
                'name': 'Buyer',
                'login': 'supplier_connector_buyer',
                'email': 'buyer@example.com',
                'group_ids': [(6, 0, [cls.env.ref('purchase.group_purchase_user').id])],
            }
        )

    def setUp(self):
        super().setUp()
        type(self).supplier = FakeSupplier()

    def run_cron(self, name):
        """Run a scheduled action the way the server does: own cursor, real commits (undone after the test)."""
        with self.enter_registry_test_mode():
            self.env.ref(f'supplier_connector.{name}').method_direct_trigger()

    def run_queue(self):
        self.run_cron('ir_cron_process_queue')

    def create_order(self, *lines, confirm=True, **values):
        """A purchase order by the buyer. Each line is (SKU, quantity) or (SKU, quantity, line values)."""
        order_lines = []
        for sku, quantity, *line_values in lines:
            product = self.get_product(sku)
            order_lines.append(
                Command.create({'product_id': product.id, 'product_qty': quantity, **(line_values or [{}])[0]})
            )
        order = self.env['purchase.order'].create(
            {'partner_id': self.vendor.id, 'user_id': self.buyer.id, 'order_line': order_lines, **values}
        )
        if confirm:
            order.button_confirm()
        return order

    def get_product(self, sku):
        """The Odoo product with this vendor code; made on first use, together with the supplier's one."""
        line = self.env['product.supplierinfo'].search(
            [('partner_id', '=', self.vendor.id), ('product_code', '=', sku)], limit=1
        )
        if not line:
            if sku not in [product['sku'] for product in self.supplier.products]:
                self.supplier.add_product(sku)
            values = {'partner_id': self.vendor.id, 'product_code': sku, 'price': 42.9}
            line = (
                self.env['product.product']
                .create({'name': f'Part {sku}', 'is_storable': True, 'seller_ids': [Command.create(values)]})
                .seller_ids
            )
        return line.product_tmpl_id.product_variant_id

    def get_activities(self, order):
        return order.activity_ids.filtered(lambda activity: activity.user_id == self.buyer)

    def get_messages(self, kind):
        return self.env['supplier.message'].search([('kind', '=', kind)], order='id')


class SupplierCase(SupplierMixin, TransactionCase):
    pass
