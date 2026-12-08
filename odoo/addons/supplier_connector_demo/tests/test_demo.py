import os

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from ..hooks import WEBHOOK_UUID, post_init_hook


@tagged('post_install', '-at_install')
class TestDemo(TransactionCase):
    def test_demo_company_uses_usd(self):
        self.assertEqual((self.env.company.name, self.env.company.currency_id.name), ('Northgate Auto Parts', 'USD'))

    def test_demo_connection_uses_environment_keys(self):
        connection = self.env['supplier.connection'].search([])
        self.assertEqual(connection.api_key, os.environ['SUPPLIER_API_KEY'])
        self.assertEqual(connection.webhook_secret, os.environ['SUPPLIER_WEBHOOK_SECRET'])
        # docker-compose.yml gives the supplier a webhook address with this UUID.
        self.assertEqual(connection.webhook_uuid, WEBHOOK_UUID)
        self.assertEqual(WEBHOOK_UUID, '6f1c1c1e-3f0e-4c55-9d7e-2b8f6a0d4e11')

    def test_demo_refuses_database_with_purchase_orders(self):
        self.env['purchase.order'].create({'partner_id': self.env.company.partner_id.id})
        with self.assertRaisesRegex(UserError, 'already has purchase orders'):
            post_init_hook(self.env)
