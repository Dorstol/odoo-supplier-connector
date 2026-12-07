from datetime import datetime, timedelta
from unittest.mock import patch

from freezegun import freeze_time
from psycopg2.errors import SerializationFailure
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout

from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import SupplierCase

START = datetime(2036, 12, 8, 9, 0)


@tagged('post_install', '-at_install')
class TestQueue(SupplierCase):
    def test_retry_schedule(self):
        with freeze_time(START):
            order = self.create_order(('PADS', 10))
        message = self.get_messages('order_send')
        self.supplier.failures = [RequestsConnectionError('refused')] * 10
        now = START
        for attempt, minutes in enumerate([1, 2, 5, 15, 30, 60, 120, 240, 480], start=1):
            with freeze_time(now):
                self.run_queue()
                self.assertEqual((message.state, message.attempts), ('pending', attempt))
                self.assertEqual(message.next_attempt_at, now + timedelta(minutes=minutes))
                self.assertEqual(order.supplier_status, 'queued')
                self.assertIn('Could not connect', order.supplier_info)
            now += timedelta(minutes=minutes)
            with freeze_time(now - timedelta(seconds=1)):
                self.run_queue()
                self.assertEqual(message.attempts, attempt)
        self.assertFalse(self.get_activities(order))
        with freeze_time(now):
            self.run_queue()
        self.assertEqual((message.state, message.attempts, order.supplier_status), ('failed', 10, 'error'))
        self.assertEqual(len(self.get_activities(order)), 1)

    def test_retry_is_scheduled_exactly(self):
        with freeze_time(START):
            self.create_order(('PADS', 10))
            self.supplier.failures = [500]
            self.run_queue()
        cron = self.env.ref('supplier_connector.ir_cron_process_queue')
        triggers = self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)])
        self.assertIn(START + timedelta(minutes=1), triggers.mapped('call_at'))

    def test_final_error_fails_at_once_and_creates_activity(self):
        order = self.create_order(('PADS', 10))
        self.supplier.failures = [422]
        self.run_queue()
        message = self.get_messages('order_send')
        self.assertEqual((message.state, message.attempts), ('failed', 1))
        self.assertEqual(order.supplier_status, 'error')
        self.assertIn('Test error 422', order.supplier_info)
        self.assertIn('Test error 422', self.get_activities(order).note)

    def test_error_in_one_message_does_not_stop_others(self):
        broken, good = self.create_order(('PADS', 1)), self.create_order(('PADS', 2))
        apply = type(broken)._apply_supplier_order

        def fail_for_broken(order, data):
            if order == broken:
                raise ZeroDivisionError("bug")
            return apply(order, data)

        with (
            patch.object(type(broken), '_apply_supplier_order', fail_for_broken),
            mute_logger('odoo.addons.supplier_connector.models.supplier_message'),
        ):
            self.run_queue()
        self.assertEqual((broken.supplier_status, good.supplier_status), ('queued', 'received'))
        self.assertIn('bug', broken.supplier_message_ids.last_error)

    def test_database_conflict_is_repeated(self):
        order = self.create_order(('PADS', 1))
        with patch.object(type(order), '_apply_supplier_order', side_effect=SerializationFailure):
            self.run_queue()
        message = self.get_messages('order_send')
        self.assertEqual((message.state, message.attempts), ('pending', 1))
        self.run_queue()
        self.assertEqual((message.state, order.supplier_status), ('done', 'received'))
        self.assertEqual(len(self.supplier.orders), 1)

    def test_error_while_saving_failure_does_not_stop_others(self):
        def write_too_big_number(message):
            # PostgreSQL refuses it only when Odoo sends the change, which is later than this call.
            message.order_id.supplier_version = 9999999999

        for error in (SerializationFailure, ZeroDivisionError, write_too_big_number):
            with self.subTest(error.__name__):
                broken, good = self.create_order(('PADS', 1)), self.create_order(('PADS', 2))
                self.supplier.failures = [422]
                with (
                    patch.object(type(broken), '_on_supplier_message_failed', side_effect=error),
                    mute_logger('odoo.addons.supplier_connector.models.supplier_message', 'odoo.sql_db'),
                ):
                    self.run_queue()
                self.assertEqual((broken.supplier_status, good.supplier_status), ('queued', 'received'))
                self.assertEqual(broken.supplier_message_ids.state, 'pending')
                broken.supplier_message_ids.state = 'cancelled'

    def test_silent_supplier_is_asked_once_per_run(self):
        with freeze_time(START):
            orders = [self.create_order(('PADS', quantity)) for quantity in (1, 2, 3)]
            self.supplier.failures = [ReadTimeout('slow')] * 3
            self.run_queue()
            self.run_queue()
        self.assertEqual(len(self.supplier.requests), 1)
        self.assertEqual(self.get_messages('order_send').mapped('attempts'), [1, 0, 0])
        self.supplier.failures = []
        with freeze_time(START + timedelta(minutes=1)):
            self.run_queue()
        self.assertEqual([order.supplier_status for order in orders], ['received'] * 3)

    def test_inactive_connection_sends_nothing(self):
        order = self.create_order(('PADS', 10))
        self.connection.active = False
        self.run_queue()
        self.assertFalse(self.supplier.requests)
        self.connection.active = True
        self.run_queue()
        self.assertEqual(order.supplier_status, 'received')

    def test_retry_rebuilds_body_after_vendor_code_fix(self):
        order = self.create_order(('PADS', 10))
        price_line = order.order_line.product_id.seller_ids
        self.supplier.products[0]['sku'] = 'PADS-NEW'
        self.run_queue()
        self.assertEqual(order.supplier_status, 'error')
        price_line.product_code = 'PADS-NEW'
        message = self.get_messages('order_send')

        message.with_user(self.buyer).action_retry()
        self.assertEqual((message.state, message.attempts, order.supplier_status), ('pending', 0, 'queued'))
        self.run_queue()
        self.assertEqual(order.supplier_status, 'received')
        self.assertEqual(self.supplier.sent('POST')[-1][3]['lines'][0]['sku'], 'PADS-NEW')

    def test_retry_sends_waiting_message_now(self):
        order = self.create_order(('PADS', 10))
        self.supplier.failures = [500]
        self.run_queue()
        self.run_queue()
        self.assertEqual(len(self.supplier.requests), 1)
        self.get_messages('order_send').action_retry()
        self.run_queue()
        self.assertEqual(order.supplier_status, 'received')

    def test_finished_messages_deleted_after_90_days_failed_kept(self):
        for status in (None, 422):
            self.create_order(('PADS', 10))
            self.supplier.failures = [status] if status else []
            self.run_queue()
        done, failed = self.get_messages('order_send')
        self.cr.execute("UPDATE supplier_message SET write_date = now() - interval '89 days'")
        self.env['supplier.message']._gc_messages()
        self.assertTrue(done.exists())
        self.cr.execute("UPDATE supplier_message SET write_date = now() - interval '91 days'")
        self.env['supplier.message']._gc_messages()
        self.assertEqual((done + failed).exists(), failed)
