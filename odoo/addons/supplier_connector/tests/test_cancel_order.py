from requests.exceptions import ReadTimeout

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import SupplierCase


@tagged('post_install', '-at_install')
class TestCancelOrder(SupplierCase):
    def send_order(self, *lines):
        order = self.create_order(*lines)
        self.run_queue()
        return order

    def get_cancelled_keys(self):
        return [request[1].split('/')[-2] for request in self.supplier.sent('POST', '/cancel')]

    def test_cancel_before_first_attempt_sends_nothing(self):
        order = self.create_order(('PADS', 10))
        order.button_cancel()
        self.run_queue()
        self.assertFalse(self.supplier.requests)
        self.assertEqual(order.supplier_status, 'cancelled')
        self.assertEqual(self.get_messages('order_send').state, 'cancelled')
        self.assertFalse(self.get_messages('order_cancel'))

    def test_cancel_sent_order(self):
        order = self.send_order(('PADS', 10))
        order.button_cancel()
        self.assertTrue(order.supplier_info)
        self.run_queue()
        self.assertEqual(self.get_cancelled_keys(), [order.supplier_order_key])
        self.assertEqual(order.supplier_status, 'cancelled')
        self.assertFalse(order.supplier_info)
        self.assertFalse(self.get_activities(order))

    def test_cancel_after_lost_answer_reaches_supplier(self):
        order = self.create_order(('PADS', 10))
        # The supplier saved the order, but the answer did not arrive.
        self.supplier._create_order(order._prepare_supplier_order())
        self.supplier.failures = [ReadTimeout('slow')]
        self.run_queue()
        order.button_cancel()
        self.assertEqual(self.get_messages('order_send').state, 'cancelled')
        self.run_queue()
        self.assertEqual(self.supplier.orders[order.supplier_order_key]['status'], 'cancelled')
        self.assertEqual(order.supplier_status, 'cancelled')

    def test_cancel_after_crash_during_request_reaches_supplier(self):
        order = self.create_order(('PADS', 10))

        class Killed(BaseException):
            """The server process stops in the middle of the request."""

        def kill():
            raise Killed

        self.supplier.before_answer = kill
        # Not assertRaises: it would also undo what was saved before the crash.
        try:
            self.run_queue()
        except Killed:
            self.supplier.before_answer = None
        self.assertIsNone(self.supplier.before_answer)
        self.env.invalidate_all()
        self.assertEqual(self.get_messages('order_send').attempts, 1)
        order.button_cancel()
        self.run_queue()
        self.assertEqual(self.get_cancelled_keys(), [order.supplier_order_key])

    def test_cancel_after_retry_reaches_supplier(self):
        order = self.create_order(('PADS', 10))
        self.supplier.failures = [401]
        self.run_queue()
        self.get_messages('order_send').action_retry()
        order.button_cancel()
        self.run_queue()
        self.assertEqual(self.get_cancelled_keys(), [order.supplier_order_key])

    def test_cancel_404_is_done(self):
        order = self.create_order(('PADS', 10))
        self.supplier.failures = [422]
        self.run_queue()
        order.button_cancel()
        self.run_queue()
        self.assertEqual(self.get_messages('order_cancel').state, 'done')
        self.assertEqual(order.supplier_status, 'cancelled')

    def test_cancel_409_creates_activity(self):
        order = self.send_order(('PADS', 10))
        self.supplier.change_order(order.supplier_order_key, 'shipped', [10])
        order.button_cancel()
        self.run_queue()
        self.assertEqual((order.state, self.get_messages('order_cancel').state), ('cancel', 'failed'))
        self.assertIn('Already shipped', self.get_activities(order).note)
        self.assertIn('Already shipped', order.supplier_info)
        self.assertEqual(order.supplier_status, 'received')

    def test_cancel_of_rejected_order_sends_nothing(self):
        order = self.send_order(('PADS', 10))
        order._apply_supplier_order(self.supplier.change_order(order.supplier_order_key, 'rejected', [0]))
        order.button_cancel()
        self.assertFalse(self.get_messages('order_cancel'))

    def test_cancel_of_ordinary_order(self):
        order = self.create_order(('PADS', 10), send_to_supplier=False)
        order.button_cancel()
        self.assertEqual((order.state, order.supplier_status), ('cancel', False))
        self.assertFalse(order.supplier_message_ids)

    def test_confirm_again_uses_new_key_and_clears_supplier_data(self):
        order = self.send_order(('PADS', 10))
        order._apply_supplier_order(self.supplier.change_order(order.supplier_order_key, 'confirmed', [8]))
        old_key = order.supplier_order_key
        order.button_cancel()
        self.run_queue()
        order.button_draft()
        self.assertFalse(order.supplier_status)
        self.assertFalse(order.order_line.supplier_answered)
        order.button_confirm()
        self.run_queue()
        self.assertNotEqual(order.supplier_order_key, old_key)
        self.assertEqual((order.supplier_status, order.supplier_version), ('received', 1))
        self.assertEqual(len(self.supplier.orders), 2)

    def test_order_confirmed_again_waits_for_cancellation(self):
        order = self.send_order(('PADS', 10))
        order.button_cancel()
        self.supplier.failures = [500]
        self.run_queue()
        order.button_draft()
        order.button_confirm()
        self.run_queue()
        self.assertEqual(order.supplier_status, 'queued')
        self.get_messages('order_cancel').action_retry()
        self.run_queue()
        self.assertEqual(order.supplier_status, 'received')
        statuses = [supplier_order['status'] for supplier_order in self.supplier.orders.values()]
        self.assertEqual(statuses, ['cancelled', 'received'])

    def test_refused_cancellation_stops_second_order(self):
        order = self.send_order(('PADS', 10))
        old_key = order.supplier_order_key
        order.button_cancel()
        order.button_draft()
        order.button_confirm()
        # Meanwhile the first order has left the supplier's warehouse.
        self.supplier.change_order(old_key, 'shipped', [10], tracking_number='MPX1')
        self.run_queue()
        self.assertEqual(list(self.supplier.orders), [old_key])
        self.assertEqual((order.supplier_order_key, order.supplier_status), (old_key, 'shipped'))
        self.assertEqual(order.supplier_tracking_number, 'MPX1')
        self.assertTrue(self.get_messages('order_send')[-1].note)
        self.assertIn('Already shipped', self.get_activities(order).note)

    def test_order_confirmed_after_refused_cancellation_is_the_same_order(self):
        order = self.send_order(('PADS', 10))
        self.supplier.change_order(order.supplier_order_key, 'shipped', [10])
        order.button_cancel()
        self.run_queue()
        order.button_draft()
        order.order_line.product_qty = 4
        order.button_confirm()
        self.run_queue()
        self.assertEqual(len(self.supplier.orders), 1)
        self.assertEqual((order.supplier_status, order.order_line.supplier_confirmed_qty), ('shipped', 10))
        self.assertTrue(order.supplier_differs)

    def test_order_is_replaced_once_cancellation_works(self):
        order = self.send_order(('PADS', 10))
        for failure in ([401], []):
            self.supplier.failures = failure
            order.button_cancel()
            self.run_queue()
            order.button_draft()
            order.button_confirm()
            self.run_queue()
            self.assertEqual(order.supplier_status, 'received')
        statuses = [supplier_order['status'] for supplier_order in self.supplier.orders.values()]
        self.assertEqual(statuses, ['cancelled', 'received'])

    def test_webhook_about_cancellation_closes_unanswered_request(self):
        order = self.send_order(('PADS', 10))
        order.button_cancel()
        self.supplier.failures = [ReadTimeout('slow')]
        self.run_queue()
        order._apply_supplier_order(self.supplier.change_order(order.supplier_order_key, 'cancelled'))
        self.assertEqual(self.get_messages('order_cancel').state, 'done')
        self.assertFalse(order.supplier_info)

    def test_retry_refused_for_cancelled_or_outdated_order(self):
        order = self.create_order(('PADS', 10))
        self.supplier.failures = [422]
        self.run_queue()
        message = self.get_messages('order_send')
        order.button_cancel()
        with self.assertRaises(UserError):
            message.action_retry()
        order.button_draft()
        order.button_confirm()
        message.sudo().state = 'failed'
        with self.assertRaises(UserError):
            message.action_retry()

    def test_supplier_cancels_open_order_creates_activity(self):
        order = self.send_order(('PADS', 10))
        order._apply_supplier_order(self.supplier.change_order(order.supplier_order_key, 'cancelled'))
        self.assertEqual((order.state, order.supplier_status), ('purchase', 'cancelled'))
        self.assertEqual(len(self.get_activities(order)), 1)
        self.assertTrue(order.supplier_info)

    def test_buyer_full_flow_without_admin_rights(self):
        product = self.get_product('PADS')
        self.env.invalidate_all()
        order_line = [Command.create({'product_id': product.id, 'product_qty': 10})]
        order = (
            self.env['purchase.order']
            .with_user(self.buyer)
            .create({'partner_id': self.vendor.id, 'order_line': order_line})
        )
        order.button_confirm()
        self.supplier.failures = [500]
        self.run_queue()
        self.assertIn('Test error 500', order.supplier_info)
        order.action_retry_supplier()
        self.run_queue()
        self.supplier.change_order(order.supplier_order_key, 'confirmed', [8])
        order.action_refresh_supplier_order()
        order.action_accept_supplier_changes()
        self.assertEqual(order.order_line.product_qty, 8)
        self.assertTrue(order.action_view_supplier_messages())
        order.supplier_message_ids.read()
        order.button_cancel()
        self.run_queue()
        self.assertEqual(order.supplier_status, 'cancelled')
        with self.assertRaises(AccessError):
            order.supplier_connection_id.read(['api_key'])
        with self.assertRaises(AccessError):
            order.supplier_message_ids.write({'state': 'done'})
