from requests.exceptions import ConnectionError as RequestsConnectionError

from odoo.exceptions import AccessError
from odoo.fields import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import SupplierCase


@tagged('post_install', '-at_install')
class TestCatalogSync(SupplierCase):
    def sync(self):
        self.run_cron('ir_cron_sync_catalogs')

    def create_product(self, code=None, barcode=False, **price_line):
        """A product; with a code, also the vendor's price line for it."""
        lines = [Command.create({'partner_id': self.vendor.id, 'product_code': code, 'price': 10, **price_line})]
        return self.env['product.product'].create(
            {'name': 'Pads', 'barcode': barcode, 'seller_ids': lines if code else []}
        )

    def test_sync_updates_price_lead_time_and_stock(self):
        product = self.create_product('PADS')
        self.supplier.add_product('PADS', price='38.50', stock=8, lead_time_days=4)
        self.sync()
        line = product.seller_ids
        self.assertEqual((line.price, line.supplier_stock, line.delay), (38.5, 8, 4))
        self.assertEqual(line.supplier_connection_id, self.connection)
        self.assertEqual(str(self.connection.last_sync_at), '2026-12-07 12:00:00')
        self.assertIn('1 updated', self.get_messages('catalog_sync').note)

    def test_sync_matches_by_barcode_and_stores_vendor_code(self):
        product = self.create_product(barcode='4000000000017')
        self.supplier.add_product('PADS', ean='4000000000017')
        self.sync()
        line = product.seller_ids
        self.assertEqual((line.partner_id, line.product_code, line.price), (self.vendor, 'PADS', 42.9))

    def test_barcode_match_updates_one_variant_only(self):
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
        right = template.product_variant_ids[1]
        right.barcode = '4000000000024'
        self.supplier.add_product('ARM-R', ean='4000000000024')
        self.sync()
        self.assertEqual(template.seller_ids.product_id, right)

    def test_unmatched_product_is_created_only_with_option(self):
        self.supplier.add_product('NEW', name='New part', ean='4000000000031')
        find = self.env['product.product'].search
        self.sync()
        self.assertFalse(find([('barcode', '=', '4000000000031')]))
        self.assertIn('1 not matched: NEW', self.get_messages('catalog_sync').note)

        self.connection.write({'create_products': True, 'last_sync_at': False})
        self.sync()
        product = find([('barcode', '=', '4000000000031')])
        self.assertEqual((product.name, product.is_storable, product.sale_ok), ('New part', True, False))
        self.assertEqual(product.seller_ids.product_code, 'NEW')

    def test_manual_tiers_and_dated_prices_are_untouched(self):
        product = self.create_product('PADS')
        plain = product.seller_ids
        tier = plain.copy({'min_qty': 100, 'price': 5})
        dated = plain.copy({'date_start': '2020-01-01', 'date_end': '2020-02-01', 'price': 6})
        self.supplier.add_product('PADS')
        self.sync()
        self.assertEqual((plain.price, tier.price, dated.price), (42.9, 5, 6))
        self.assertEqual(len(product.seller_ids), 3)

    def test_other_vendor_with_same_code_is_untouched(self):
        other = self.env['res.partner'].create({'name': 'Other vendor'})
        product = self.create_product('PADS', partner_id=other.id)
        self.supplier.add_product('PADS')
        self.sync()
        self.assertEqual(product.seller_ids.price, 10)

    def test_bad_item_is_skipped_and_listed(self):
        good, euro, broken = (self.create_product(code) for code in ('GOOD', 'EURO', 'BROKEN'))
        self.supplier.add_product('EURO', currency='EUR')
        self.supplier.add_product('BROKEN', price='n/a')
        self.supplier.add_product('GOOD')
        self.sync()
        self.assertEqual([p.seller_ids.price for p in (good, euro, broken)], [42.9, 10, 10])
        message = self.get_messages('catalog_sync')
        self.assertIn('EURO: price is in EUR, expected USD', message.last_error)
        self.assertIn('BROKEN', message.last_error)
        self.assertTrue(self.connection.last_sync_at)

    def test_next_sync_starts_5_minutes_before_previous_server_time(self):
        self.supplier.add_product('PADS')
        self.sync()
        self.sync()
        first, second = self.supplier.requests
        self.assertNotIn('updated_since', first[2])
        self.assertEqual(second[2]['updated_since'], ['2026-12-07T11:55:00+00:00'])

    def test_interrupted_sync_continues_from_saved_page(self):
        products = {sku: self.create_product(sku) for sku in (f'P{i}' for i in range(250))}
        for sku in products:
            self.supplier.add_product(sku)
        outage = RequestsConnectionError('refused')

        def fail_on_second_page():
            if self.supplier.requests[-1][2]['offset'] == ['200']:
                self.supplier.failures = [outage]

        self.supplier.before_answer = fail_on_second_page
        self.sync()
        self.assertEqual((products['P0'].seller_ids.price, products['P249'].seller_ids.price), (42.9, 10))
        self.assertFalse(self.connection.last_sync_at)
        message = self.get_messages('catalog_sync')
        self.assertEqual((message.state, message.attempts), ('failed', 1))
        self.assertIn('Could not connect', message.last_error)

        self.sync()
        self.assertEqual(self.get_messages('catalog_sync'), message)
        self.assertEqual(message.attempts, 2)

        self.supplier.before_answer = None
        self.sync()
        self.assertEqual(
            [request[2]['offset'] for request in self.supplier.requests], [['0'], ['200'], ['200'], ['200']]
        )
        self.assertEqual(products['P249'].seller_ids.price, 42.9)
        self.assertTrue(self.connection.last_sync_at)

    def test_sync_now_reads_whole_catalog(self):
        self.supplier.add_product('PADS')
        self.sync()
        product = self.create_product('PADS')
        self.sync()
        self.assertEqual(product.seller_ids.price, 10)
        self.connection.action_sync_catalog()
        self.sync()
        self.assertEqual(product.seller_ids.price, 42.9)

    def test_next_sync_creates_products_after_option_is_turned_on(self):
        self.supplier.add_product('NEW', ean='4000000000031')
        self.sync()
        self.connection.create_products = True
        self.sync()
        self.assertTrue(self.env['product.product'].search([('barcode', '=', '4000000000031')]))

    def test_price_in_other_currency_is_replaced_with_currency(self):
        euro = self.env.ref('base.EUR')
        euro.active = True
        line = self.create_product('PADS', currency_id=euro.id).seller_ids
        self.supplier.add_product('PADS', price='10.00', stock=0, lead_time_days=line.delay)
        self.sync()
        self.assertEqual((line.price, line.currency_id), (10, self.connection.currency_id))

    def test_item_refused_by_database_is_skipped_and_listed(self):
        self.connection.create_products = True
        self.supplier.add_product('HUGE', stock=9999999999)
        self.supplier.add_product('NAMELESS', name=None)
        self.supplier.add_product('GOOD')
        with mute_logger('odoo.sql_db'):
            self.sync()
        codes = self.env['product.supplierinfo'].search([('partner_id', '=', self.vendor.id)]).mapped('product_code')
        self.assertEqual(codes, ['GOOD'])
        errors = self.get_messages('catalog_sync').last_error
        self.assertIn('HUGE: ', errors)
        self.assertIn('NAMELESS: ', errors)

    def test_nonsense_from_one_supplier_does_not_stop_others(self):
        vendor = self.env['res.partner'].create({'name': 'Second vendor'})
        self.connection.copy({'partner_id': vendor.id, 'active': True})
        self.supplier.failures = ['{"items": [null], "total": 1, "server_time": "2026-12-07T12:00:00"}']
        with mute_logger('odoo.addons.supplier_connector.models.supplier_connection'):
            self.sync()
        self.assertEqual(len(self.supplier.requests), 2)
        self.assertEqual(self.get_messages('catalog_sync').state, 'failed')

    def test_sync_without_changes_writes_no_journal_row(self):
        self.create_product('PADS')
        self.supplier.add_product('PADS', updated_at='2026-12-07T12:00:00+00:00')
        self.sync()
        self.assertEqual(len(self.get_messages('catalog_sync')), 1)
        self.sync()
        self.assertEqual(len(self.supplier.requests), 2)
        self.assertEqual(len(self.get_messages('catalog_sync')), 1)

    def test_one_failing_supplier_does_not_stop_others(self):
        vendor = self.env['res.partner'].create({'name': 'Second vendor'})
        self.connection.copy({'partner_id': vendor.id, 'active': True})
        self.supplier.failures = [500]
        self.sync()
        self.assertEqual(len(self.supplier.requests), 2)

    def test_sync_button_is_for_purchase_managers(self):
        with self.assertRaises(AccessError):
            self.connection.with_user(self.buyer).action_sync_catalog()
        self.buyer.group_ids += self.env.ref('purchase.group_purchase_manager')
        cron = self.env.ref('supplier_connector.ir_cron_sync_catalogs')
        self.connection.with_user(self.buyer).action_sync_catalog()
        self.assertEqual(self.env['ir.cron.trigger'].search_count([('cron_id', '=', cron.id)]), 1)
