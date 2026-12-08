from psycopg2 import IntegrityError
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import file_open, mute_logger

from ..api_client import SupplierClient, SupplierError
from .common import API_KEY, BASE_URL, SupplierCase


@tagged('post_install', '-at_install')
class TestConnection(SupplierCase):
    def test_one_active_connection_per_vendor_and_company(self):
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.cr.savepoint():
            self.connection.copy({'active': True})
        second = self.connection.copy()
        self.assertFalse(second.active)
        self.assertNotEqual(second.webhook_secret, self.connection.webhook_secret)
        self.connection.active = False
        second.active = True

    def test_buyer_reads_connection_but_not_secrets(self):
        connection = self.connection.with_user(self.buyer)
        self.assertEqual(connection.name, 'Meridian API')
        for field in ('api_key', 'webhook_secret'):
            with self.assertRaises(AccessError):
                connection.read([field])
        with self.assertRaises(AccessError):
            connection.base_url = 'http://evil.test'

    def test_find_connection_by_contact_of_vendor(self):
        contact = self.env['res.partner'].create({'name': 'Sales desk', 'parent_id': self.vendor.id})
        find = self.env['supplier.connection']._find_for
        self.assertEqual(find(contact, self.env.company), self.connection)
        self.assertFalse(find(self.buyer.partner_id, self.env.company))
        other_company = self.env['res.company'].create({'name': 'Other company'})
        self.assertFalse(find(self.vendor, other_company))

    def test_neutralize_deactivates_connections(self):
        self.env.flush_all()
        with file_open('supplier_connector/data/neutralize.sql') as file:
            self.cr.execute(file.read())
        self.env.invalidate_all()
        self.assertFalse(self.connection.active)

    def test_connection_button(self):
        self.assertEqual(self.connection.action_test_connection()['params']['type'], 'success')
        self.connection.api_key = 'wrong'
        with self.assertRaisesRegex(UserError, 'Wrong key'):
            self.connection.action_test_connection()

    def _get_error(self, failure):
        self.supplier.failures = [failure]
        with self.assertRaises(SupplierError) as caught:
            SupplierClient(BASE_URL, API_KEY).get_order('key')
        return caught.exception

    def test_outage_message_has_no_technical_details(self):
        for failure, message in (
            (RequestsConnectionError('HTTPConnectionPool'), "Could not connect to the supplier (ConnectionError)"),
            (ReadTimeout('HTTPConnectionPool'), "The supplier did not answer in time"),
        ):
            self.supplier.failures = [failure]
            with self.subTest(message), self.assertRaises(SupplierError) as caught:
                self.connection._get_client().get_products(None, 1, 0)
            self.assertEqual(str(caught.exception), message)

    def test_timeout_500_429_and_bad_json_are_temporary(self):
        for failure in (RequestsConnectionError('refused'), ReadTimeout('slow'), 500, 503, 429, '<html>', '[]'):
            with self.subTest(failure=failure):
                self.assertTrue(self._get_error(failure).temporary)

    def test_redirect_401_404_409_422_are_final(self):
        for status in (302, 401, 404, 409, 422):
            with self.subTest(status=status):
                error = self._get_error(status)
                self.assertFalse(error.temporary)
                self.assertEqual(error.status, status)
                self.assertIn(f'Test error {status}', str(error))
