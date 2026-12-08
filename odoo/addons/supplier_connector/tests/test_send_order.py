from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import SupplierCase


@tagged('post_install', '-at_install')
class TestSendOrder(SupplierCase):
    def get_sent_lines(self):
        return [(line['sku'], line['quantity']) for line in self.supplier.sent('POST')[-1][3]['lines']]

    def test_confirm_queues_message_without_http_call(self):
        order = self.create_order(('PADS', 10))
        self.assertEqual((order.state, order.supplier_status), ('purchase', 'queued'))
        self.assertFalse(self.supplier.requests)
        message = self.get_messages('order_send')
        self.assertEqual((message.order_id, message.state), (order, 'pending'))

        self.run_queue()
        request = self.supplier.sent('POST', '/orders')[0][3]
        self.assertEqual(
            request,
            {
                'client_order_id': order.supplier_order_key,
                'client_reference': order.name,
                'lines': [{'line_ref': str(order.order_line.id), 'sku': 'PADS', 'quantity': 10}],
            },
        )
        self.assertEqual((order.supplier_status, order.supplier_order_number), ('received', 'SO-000001'))
        self.assertEqual((message.state, message.attempts), ('done', 1))

    def test_confirm_starts_the_queue(self):
        cron = self.env.ref('supplier_connector.ir_cron_process_queue')
        triggers = self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)])
        self.create_order(('PADS', 10))
        self.assertEqual(len(self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)]) - triggers), 1)

    def test_rolled_back_confirm_leaves_no_message(self):
        order = self.create_order(('PADS', 10), confirm=False)
        with self.assertRaises(ZeroDivisionError), self.cr.savepoint():
            order.button_confirm()
            self.assertTrue(self.get_messages('order_send'))
            raise ZeroDivisionError
        self.assertFalse(self.get_messages('order_send'))

    def test_order_waiting_for_approval_is_queued_after_approval(self):
        self.env.company.write({'po_double_validation': 'two_step', 'po_double_validation_amount': 100})
        order = self.create_order(('PADS', 10), confirm=False)
        order.with_user(self.buyer).button_confirm()
        self.assertEqual(order.state, 'to approve')
        self.assertFalse(self.get_messages('order_send'))
        order.button_approve()
        self.assertEqual(len(self.get_messages('order_send')), 1)

    def test_confirm_refused_without_vendor_code(self):
        order = self.create_order(('PADS', 10), confirm=False)
        order.order_line.product_id.seller_ids.product_code = False
        with self.assertRaisesRegex(UserError, 'Part PADS'):
            order.button_confirm()

    def test_confirm_refused_with_fractional_vendor_quantity(self):
        order = self.create_order(('PADS', 1.5), confirm=False)
        with self.assertRaisesRegex(UserError, 'Part PADS'):
            order.button_confirm()

    def test_confirm_refused_in_other_currency(self):
        euro = self.env.ref('base.EUR')
        euro.active = True
        order = self.create_order(('PADS', 1), confirm=False, currency_id=euro.id)
        with self.assertRaisesRegex(UserError, 'USD'):
            order.button_confirm()

    def test_service_and_zero_lines_are_not_sent(self):
        service = self.env['product.product'].create({'name': 'Freight', 'type': 'service'})
        order = self.create_order(('PADS', 2), ('FILTER', 0), confirm=False)
        order.order_line = [
            Command.create({'product_id': service.id, 'product_qty': 1}),
            Command.create({'display_type': 'line_note', 'name': 'Call before delivery', 'product_qty': 0}),
        ]
        order.button_confirm()
        self.run_queue()
        self.assertEqual(self.get_sent_lines(), [('PADS', 2)])

    def test_order_without_goods_is_not_sent(self):
        order = self.create_order(('PADS', 0))
        self.assertFalse(order.supplier_status)
        self.assertFalse(self.get_messages('order_send'))

    def test_unchecked_order_is_not_sent(self):
        order = self.create_order(('PADS', 1.5), send_to_supplier=False)
        self.assertEqual(order.state, 'purchase')
        self.assertFalse(order.supplier_status)
        self.assertFalse(self.get_messages('order_send'))

    def test_vendor_without_connection_works_as_usual(self):
        order = self.create_order(('PADS', 1.5), partner_id=self.buyer.partner_id.id)
        self.assertEqual((order.state, order.supplier_status), ('purchase', False))

    def test_order_in_dozens_is_sent_in_vendor_units(self):
        self.create_order(('PADS', 2, {'product_uom_id': self.env.ref('uom.product_uom_dozen').id}))
        self.run_queue()
        self.assertEqual(self.get_sent_lines(), [('PADS', 24)])

    def test_variants_are_sent_with_their_own_codes(self):
        attribute = self.env['product.attribute'].create(
            {'name': 'Side', 'value_ids': [Command.create({'name': 'Left'}), Command.create({'name': 'Right'})]}
        )
        template = self.env['product.template'].create(
            {
                'name': 'Control arm',
                'attribute_line_ids': [
                    Command.create({'attribute_id': attribute.id, 'value_ids': attribute.value_ids.ids})
                ],
            }
        )
        codes = ('ARM-L', 'ARM-R')
        for variant, code in zip(template.product_variant_ids, codes):
            self.supplier.add_product(code)
            values = {'partner_id': self.vendor.id, 'product_code': code, 'product_id': variant.id}
            template.seller_ids = [Command.create(values)]
        lines = [Command.create({'product_id': variant.id}) for variant in template.product_variant_ids]
        self.env['purchase.order'].create({'partner_id': self.vendor.id, 'order_line': lines}).button_confirm()
        self.run_queue()
        self.assertEqual(self.get_sent_lines(), [(code, 1) for code in codes])
