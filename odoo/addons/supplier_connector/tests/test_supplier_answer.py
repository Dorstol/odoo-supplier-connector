from datetime import timedelta

from freezegun import freeze_time
from requests.exceptions import ReadTimeout

from odoo import fields
from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import Form, new_test_user, tagged
from odoo.tools import mute_logger

from .common import SupplierCase


@tagged('post_install', '-at_install')
class TestSupplierAnswer(SupplierCase):
    def send_order(self, *lines, **values):
        order = self.create_order(*lines, **values)
        self.run_queue()
        return order

    def answer(self, order, status, *args, **kwargs):
        """The supplier changes the order and Odoo learns about it."""
        data = self.supplier.change_order(order.supplier_order_key, status, *args, **kwargs)
        return order._apply_supplier_order(data)

    def receive(self, order, quantity):
        picking = order.picking_ids
        picking.move_ids.write({'quantity': quantity, 'picked': True})
        picking.with_context(skip_backorder=True).button_validate()

    def lose_answer(self, *lines):
        """The supplier saves the order, but its answer does not arrive."""
        order = self.create_order(*lines)
        self.supplier._create_order(order._prepare_supplier_order())
        self.supplier.failures = [ReadTimeout('slow')]
        self.run_queue()
        self.assertEqual(order.supplier_status, 'queued')
        return order

    def test_update_closes_unanswered_request(self):
        order = self.lose_answer(('PADS', 10))
        self.answer(order, 'confirmed', [8])
        self.assertEqual(self.get_messages('order_send').state, 'done')
        self.assertFalse(order.supplier_can_retry)
        self.assertEqual(order.supplier_status, 'confirmed')
        self.assertIn('other quantities', order.supplier_info)

    def test_lost_answer_does_not_reach_next_order(self):
        order = self.lose_answer(('PADS', 10))
        self.answer(order, 'rejected', [0])
        order.button_cancel()
        order.button_draft()
        order.order_line.product_qty = 3
        order.button_confirm()
        with freeze_time(fields.Datetime.now() + timedelta(hours=1)):
            self.run_queue()
        self.assertEqual((order.supplier_status, order.supplier_version), ('received', 1))
        self.assertEqual(order.supplier_order_number, 'SO-000002')

    def test_older_version_is_ignored(self):
        order = self.send_order(('PADS', 10))
        confirmed = dict(self.supplier.change_order(order.supplier_order_key, 'confirmed', [10]))
        self.assertTrue(self.answer(order, 'shipped', tracking_number='MPX1'))
        self.assertFalse(order._apply_supplier_order(confirmed))
        self.assertEqual((order.supplier_status, order.supplier_version), ('shipped', 3))

    def test_equal_confirmation_has_no_difference_and_sets_acknowledged(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10])
        self.assertTrue(order.acknowledged)
        self.assertFalse(order.supplier_differs)
        self.assertFalse(order.supplier_info)
        self.assertFalse(self.get_activities(order))

    def test_short_confirmation_marks_difference_and_keeps_order_quantity(self):
        order = self.send_order(('PADS', 10), ('FILTER', 2))
        self.answer(order, 'confirmed', [8, 2])
        pads = order.order_line[0]
        self.assertEqual((pads.product_qty, pads.supplier_confirmed_qty), (10, 8))
        self.assertTrue(order.supplier_differs)
        self.assertTrue(order.supplier_info)
        activity = self.get_activities(order)
        self.assertEqual(len(activity), 1)
        self.assertIn('Part PADS: 10 × $&nbsp;42.90 → 8 × $&nbsp;42.90', activity.note)
        self.assertNotIn('Part FILTER', activity.note)
        self.assertIn(order, order.search([('supplier_differs', '=', True)]))

        self.answer(order, 'shipped')
        self.assertEqual(len(self.get_activities(order)), 1)

    def test_price_change_marks_difference(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10], price='45.50')
        self.assertTrue(order.supplier_differs)
        self.assertEqual(order.order_line.price_unit, 42.9)

    def test_confirmed_quantity_converts_back(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        order = self.send_order(('PADS', 2, {'product_uom_id': dozen.id}))
        self.answer(order, 'confirmed', [12], price='42.90')
        line = order.order_line
        self.assertEqual(line.supplier_confirmed_qty, 1)
        self.assertAlmostEqual(line.supplier_confirmed_price, 514.8)
        order.action_accept_supplier_changes()
        self.assertEqual((line.product_qty, line.product_uom_id), (1, dozen))
        self.assertFalse(order.supplier_differs)

    def test_accept_updates_lines_and_receipt(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [8], price='45.50', expected_date='2036-12-11')
        activity = self.get_activities(order)
        order.with_user(self.buyer).action_accept_supplier_changes()
        line = order.order_line
        self.assertEqual((line.product_qty, line.price_unit), (8, 45.5))
        self.assertEqual(str(line.date_planned.date()), '2036-12-11')
        self.assertEqual(order.picking_ids.move_ids.mapped('product_uom_qty'), [8])
        self.assertFalse(order.supplier_differs)
        self.assertFalse(activity.active)

    def test_accept_part_of_a_dozen_switches_to_supplier_unit(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        order = self.send_order(('PADS', 2, {'product_uom_id': dozen.id}))
        self.answer(order, 'confirmed', [20])
        order.action_accept_supplier_changes()
        line = order.order_line
        self.assertEqual((line.product_qty, line.product_uom_id), (20, self.env.ref('uom.product_uom_unit')))
        self.assertEqual(order.amount_untaxed, 858)
        self.assertFalse(order.supplier_differs)
        self.assertEqual(sum(order.picking_ids.move_ids.mapped('product_qty')), 20)
        self.receive(order, 20)
        self.assertEqual((line.product_id.qty_available, line.qty_received), (20, 20))

    def test_accept_zero_confirmed_line(self):
        order = self.send_order(('PADS', 10), ('FILTER', 2))
        self.answer(order, 'confirmed', [10, 0])
        order.action_accept_supplier_changes()
        self.assertEqual(order.order_line.mapped('product_qty'), [10, 0])
        active_moves = order.picking_ids.move_ids.filtered(lambda move: move.state != 'cancel')
        self.assertEqual(active_moves.product_id, order.order_line[0].product_id)
        self.assertFalse(order.supplier_differs)

    def test_accept_after_partial_receipt(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [8])
        self.receive(order, 8)
        self.assertEqual(order.order_line.qty_received, 8)
        order.action_accept_supplier_changes()
        self.assertEqual(order.order_line.product_qty, 8)
        waiting = order.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))
        self.assertFalse(waiting)
        self.assertEqual(order.order_line.qty_received, 8)

    def test_accept_with_supplier_discount_line(self):
        order = self.send_order(('PADS', 10, {'price_unit': 50, 'discount': 10}))
        self.answer(order, 'confirmed', [10], price='45.00')
        self.assertFalse(order.supplier_differs)
        order.order_line.discount = 0
        self.assertTrue(order.supplier_differs)
        order.action_accept_supplier_changes()
        self.assertEqual(order.order_line.price_unit, 45)

    def test_editing_sent_order_marks_difference(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10])
        order.order_line.product_qty = 12
        self.assertTrue(order.supplier_differs)

    def test_line_added_after_sending_marks_difference(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10])
        order.order_line = [Command.create({'product_id': self.get_product('FILTER').id, 'product_qty': 2})]
        self.assertTrue(order.supplier_differs)
        order.action_accept_supplier_changes()
        self.assertEqual(order.order_line.mapped('product_qty'), [10, 0])
        self.assertFalse(order.supplier_differs)

    def test_answer_for_removed_line_is_ignored(self):
        order = self.send_order(('PADS', 10))
        self.supplier.orders[order.supplier_order_key]['lines'].append(
            {'line_ref': '0', 'sku': 'GONE', 'quantity': 1, 'confirmed_quantity': 1, 'price': '1.00'}
        )
        self.answer(order, 'confirmed', [10])
        self.assertEqual(order.supplier_status, 'confirmed')

    def test_expected_date_is_same_day_for_buyer_in_los_angeles(self):
        self.env.company.partner_id.tz = self.buyer.tz = 'America/Los_Angeles'
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10], expected_date='2036-12-11')
        shown = fields.Datetime.context_timestamp(order.with_context(tz=self.buyer.tz), order.date_planned)
        self.assertEqual(str(shown.date()), '2036-12-11')

    def test_expected_date_moves_receipt(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10], expected_date='2036-12-11')
        picking = order.picking_ids
        self.assertEqual({str(d.date()) for d in (picking.scheduled_date, picking.date_deadline)}, {'2036-12-11'})

    def test_buyers_own_date_stays_until_supplier_changes_it(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10], expected_date='2036-12-11')
        order.order_line.date_planned = '2036-12-15 12:00:00'
        self.answer(order, 'shipped')
        self.assertEqual(str(order.order_line.date_planned.date()), '2036-12-15')
        self.answer(order, 'shipped', expected_date='2036-12-18')
        self.assertEqual(str(order.order_line.date_planned.date()), '2036-12-18')

    def test_rejected_order_creates_activity(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'rejected', [0])
        self.assertEqual(len(self.get_activities(order)), 1)
        self.assertTrue(order.supplier_info)
        self.assertFalse(order.acknowledged)

    def test_each_change_by_supplier_gives_buyer_one_task(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10])
        self.assertFalse(self.get_activities(order))
        self.answer(order, 'confirmed', [9])
        self.answer(order, 'shipped', [8])
        activity = self.get_activities(order)
        self.assertEqual(len(activity), 1)
        self.assertIn('→ 8 ×', activity.note)

    def test_tracking_number_on_receipt(self):
        order = self.send_order(('PADS', 10))
        self.answer(order, 'confirmed', [10])
        self.answer(order, 'shipped', tracking_number='MPX000000001US')
        self.assertEqual(order.picking_ids.supplier_tracking_number, 'MPX000000001US')

    def test_409_on_send_applies_supplier_version(self):
        order = self.create_order(('PADS', 10))
        # The first answer is lost, then the buyer changes the order before the next attempt.
        self.supplier._create_order(order._prepare_supplier_order())
        order.order_line.product_qty = 12
        self.get_messages('order_send').action_retry()
        self.run_queue()
        self.assertEqual((order.supplier_status, self.get_messages('order_send').state), ('received', 'done'))
        self.assertEqual(len(self.supplier.orders), 1)
        self.answer(order, 'confirmed', [10])
        self.assertTrue(order.supplier_differs)

    def test_hourly_check_updates_only_stale_open_orders(self):
        stale, closed = self.send_order(('PADS', 1)), self.send_order(('PADS', 2))
        self.answer(closed, 'shipped')
        with freeze_time(fields.Datetime.now() + timedelta(minutes=61)):
            fresh = self.send_order(('PADS', 3))
            for order in (stale, closed, fresh):
                self.supplier.change_order(order.supplier_order_key, 'confirmed', [1])
            self.supplier.requests.clear()
            self.run_cron('ir_cron_check_open_orders')
        self.assertEqual([request[1].split('/')[-1] for request in self.supplier.requests], [stale.supplier_order_key])
        self.assertEqual(stale.supplier_status, 'confirmed')

    def test_hourly_check_survives_outage(self):
        orders = self.send_order(('PADS', 1)) + self.send_order(('PADS', 2))
        with freeze_time(fields.Datetime.now() + timedelta(minutes=61)):
            for order in orders:
                self.supplier.change_order(order.supplier_order_key, 'confirmed', [1])
            self.supplier.failures = [404]
            self.run_cron('ir_cron_check_open_orders')
        self.assertEqual(orders.mapped('supplier_status'), ['received', 'confirmed'])

    def test_broken_answer_does_not_stop_hourly_check(self):
        broken, good = self.send_order(('PADS', 1)), self.send_order(('PADS', 2))
        for order in (broken, good):
            self.supplier.change_order(order.supplier_order_key, 'confirmed', [1])
        del self.supplier.orders[broken.supplier_order_key]['tracking_number']
        with (
            freeze_time(fields.Datetime.now() + timedelta(hours=2)),
            mute_logger('odoo.addons.supplier_connector.models.purchase_order'),
        ):
            self.run_cron('ir_cron_check_open_orders')
        self.assertEqual((broken.supplier_status, good.supplier_status), ('received', 'confirmed'))

    def test_hourly_check_asks_silent_supplier_once(self):
        for quantity in (1, 2, 3):
            self.send_order(('PADS', quantity))
        self.supplier.requests.clear()
        self.supplier.failures = [ReadTimeout('slow')] * 3
        with freeze_time(fields.Datetime.now() + timedelta(hours=2)):
            self.run_cron('ir_cron_check_open_orders')
            self.run_cron('ir_cron_check_open_orders')
        self.assertEqual(len(self.supplier.requests), 1)

    def test_refresh_button(self):
        order = self.send_order(('PADS', 10))
        self.supplier.change_order(order.supplier_order_key, 'confirmed', [10])
        order.with_user(self.buyer).action_refresh_supplier_order()
        self.assertEqual(order.supplier_status, 'confirmed')
        self.supplier.failures = [500]
        with self.assertRaisesRegex(UserError, 'Test error 500'):
            order.action_refresh_supplier_order()

    def test_accountant_opens_order(self):
        order = self.send_order(('PADS', 10))
        accountant = new_test_user(self.env, 'supplier_connector_accountant', groups='account.group_account_invoice')
        self.env.invalidate_all()
        self.assertEqual(Form(order.with_user(accountant)).supplier_status, 'received')

    def test_order_form_shows_vendor_stock(self):
        product = self.get_product('PADS')
        product.seller_ids.write({'supplier_stock': 24, 'supplier_connection_id': self.connection.id})
        form = Form(self.env['purchase.order'].with_user(self.buyer))
        form.partner_id = self.vendor
        with form.order_line.new() as line:
            line.product_id = product
            self.assertEqual(line.supplier_stock, 24)
        order = form.save()
        order.order_line.product_uom_id = self.env.ref('uom.product_uom_dozen')
        self.assertEqual(order.order_line.supplier_stock, 2)
