import json
import time
import uuid

from odoo.tests import HttpCase, tagged

from ..controllers.webhook import sign
from .common import SupplierMixin


@tagged('post_install', '-at_install')
class TestWebhook(SupplierMixin, HttpCase):
    def run_cron(self, name):
        # HttpCase has already switched the registry to test mode.
        self.env.ref(f'supplier_connector.{name}').method_direct_trigger()

    def send_order(self):
        order = self.create_order(('PADS', 10))
        self.run_queue()
        return order

    def change_order(self, order, status, *args, **kwargs):
        """The event the supplier sends after it has changed the order."""
        data = self.supplier.change_order(order.supplier_order_key, status, *args, **kwargs)
        event = {'event_id': str(uuid.uuid4()), 'type': 'order.updated', 'order': data}
        return json.dumps(event).encode()

    def post(self, body, *, secret='secret', age=0, webhook_uuid=None, headers=None):
        timestamp = str(int(time.time()) - age)
        if headers is None:
            headers = {'X-Supplier-Timestamp': timestamp, 'X-Supplier-Signature': sign(secret, timestamp, body)}
        response = self.url_open(
            f'/supplier_connector/webhook/{webhook_uuid or self.connection.webhook_uuid}',
            data=body,
            headers={'Content-Type': 'application/json', **headers},
        )
        return response.status_code

    def test_signature_matches_supplier_api(self):
        # The supplier API has a test with the same values.
        self.assertEqual(
            sign('secret', '1765100000', b'{"event_id":"1"}'),
            'sha256=3f13608b6200d7b9288ec088918a3693ab62c7176799ffe97ef3d34963fec160',
        )

    def test_valid_event_is_saved_and_applied(self):
        order = self.send_order()
        self.assertEqual(self.post(self.change_order(order, 'confirmed', [10])), 200)
        message = self.get_messages('webhook')
        self.assertEqual((message.state, order.supplier_status), ('pending', 'received'))
        self.run_queue()
        self.assertEqual((message.state, message.order_id), ('done', order))
        self.assertEqual((order.supplier_status, order.order_line.supplier_confirmed_qty), ('confirmed', 10))

    def test_wrong_signature_401(self):
        body = self.change_order(self.send_order(), 'confirmed', [10])
        self.assertEqual(self.post(body, secret='other'), 401)
        self.assertEqual(self.post(b'not json', secret='other'), 401)
        self.assertFalse(self.get_messages('webhook'))

    def test_timestamp_6_minutes_off_401(self):
        body = self.change_order(self.send_order(), 'confirmed', [10])
        self.assertEqual(self.post(body, age=360), 401)
        self.assertEqual(self.post(body, age=-360), 401)
        self.assertEqual(self.post(body, age=240), 200)

    def test_missing_or_broken_headers_401(self):
        self.assertEqual(self.post(b'{}', headers={}), 401)
        signature = {'X-Supplier-Signature': sign('secret', 'soon', b'{}')}
        self.assertEqual(self.post(b'{}', headers={'X-Supplier-Timestamp': 'soon', **signature}), 401)
        timestamp = {'X-Supplier-Timestamp': str(int(time.time()))}
        self.assertEqual(self.post(b'{}', headers={'X-Supplier-Signature': b'\xe9', **timestamp}), 401)

    def test_unknown_and_inactive_connection_404(self):
        body = self.change_order(self.send_order(), 'confirmed', [10])
        self.assertEqual(self.post(body, webhook_uuid=str(uuid.uuid4())), 404)
        self.connection.active = False
        self.assertEqual(self.post(body), 404)

    def test_body_over_1_mb_413(self):
        self.assertEqual(self.post(b' ' * (1024 * 1024 + 1)), 413)

    def test_bad_json_400(self):
        for body in (b'not json', b'\xff', b'[]', b'{}', b'{"event_id": "1", "type": "order.updated", "order": []}'):
            with self.subTest(body=body):
                self.assertEqual(self.post(body), 400)
        self.assertFalse(self.get_messages('webhook'))

    def test_unknown_event_type_is_accepted_and_skipped(self):
        self.assertEqual(self.post(b'{"event_id": "1", "type": "product.updated"}'), 200)
        self.assertFalse(self.get_messages('webhook'))

    def test_repeated_event_returns_200_once(self):
        body = self.change_order(self.send_order(), 'confirmed', [10])
        self.assertEqual([self.post(body), self.post(body)], [200, 200])
        self.assertEqual(len(self.get_messages('webhook')), 1)

    def test_event_for_old_order_key_is_ignored(self):
        order = self.send_order()
        body = self.change_order(order, 'confirmed', [10])
        order.button_cancel()
        self.run_queue()
        order.button_draft()
        order.button_confirm()
        self.run_queue()
        self.assertEqual(self.post(body), 200)
        self.run_queue()
        self.assertEqual((self.get_messages('webhook').state, order.supplier_status), ('ignored', 'received'))

    def test_event_from_another_connection_is_ignored(self):
        order = self.send_order()
        body = self.change_order(order, 'confirmed', [10])
        other_vendor = self.env['res.partner'].create({'name': 'Other', 'is_company': True})
        other = self.connection.copy({'partner_id': other_vendor.id, 'active': True, 'webhook_secret': 'secret'})
        self.assertEqual(self.post(body, webhook_uuid=other.webhook_uuid), 200)
        self.run_queue()
        self.assertEqual((self.get_messages('webhook').state, order.supplier_status), ('ignored', 'received'))

    def test_events_out_of_order_end_as_shipped(self):
        order = self.send_order()
        confirmed = self.change_order(order, 'confirmed', [10])
        shipped = self.change_order(order, 'shipped', tracking_number='MPX1')
        self.assertEqual([self.post(shipped), self.post(confirmed)], [200, 200])
        self.run_queue()
        self.assertEqual(self.get_messages('webhook').mapped('state'), ['done', 'ignored'])
        self.assertEqual((order.supplier_status, order.supplier_tracking_number), ('shipped', 'MPX1'))
