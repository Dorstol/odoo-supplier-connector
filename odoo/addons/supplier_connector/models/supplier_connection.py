import logging
import secrets
import uuid
from datetime import UTC, timedelta

import psycopg2

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from ..api_client import SupplierClient, SupplierError

_logger = logging.getLogger(__name__)

PAGE_SIZE = 200
# Repeat the last minutes of the previous sync: a change saved by the supplier while we were reading could be missed.
SYNC_OVERLAP = timedelta(minutes=5)
# Makes the next sync read the whole catalog, not only what changed at the supplier.
FULL_SYNC = {'last_sync_at': False, 'sync_offset': 0}


class SupplierConnection(models.Model):
    _name = 'supplier.connection'
    _description = "Supplier Connection"
    _order = 'sequence, id'
    _check_company_auto = True

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, help="An archived connection sends and receives nothing.")
    partner_id = fields.Many2one(
        'res.partner',
        string="Vendor",
        required=True,
        check_company=True,
        domain=[('is_company', '=', True)],
        help="Purchase orders for this vendor are sent through the connection.",
    )
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(
        'res.currency',
        required=True,
        default=lambda self: self.env.company.currency_id,
        help="The supplier's currency. Orders in another currency are not sent.",
    )
    user_id = fields.Many2one(
        'res.users',
        string="Responsible",
        default=lambda self: self.env.user,
        help="Gets the tasks for orders that have no buyer.",
    )
    base_url = fields.Char(string="API URL", required=True)
    api_key = fields.Char(string="API Key", required=True, groups='base.group_system')
    webhook_secret = fields.Char(
        required=True,
        copy=False,
        groups='base.group_system',
        default=lambda self: secrets.token_urlsafe(32),
        help="The supplier signs its updates with this secret. Replace it if the supplier gave you another one.",
    )
    webhook_uuid = fields.Char(required=True, readonly=True, copy=False, default=lambda self: str(uuid.uuid4()))
    webhook_url = fields.Char(
        string="Webhook URL", compute='_compute_webhook_url', help="Give this address to the supplier."
    )
    create_products = fields.Boolean(
        string="Create Missing Products",
        help="Create a product for every catalog item that has no match by vendor code or barcode. "
        "New products can be purchased, but not sold until you allow it and set a price.",
    )
    last_sync_at = fields.Datetime(string="Last Sync", readonly=True, copy=False)
    # A sync in progress: where to continue after an error or when the scheduled action runs out of time.
    sync_offset = fields.Integer(readonly=True, copy=False)
    sync_started_at = fields.Datetime(readonly=True, copy=False)

    _unique_vendor = models.UniqueIndex(
        '(partner_id, company_id) WHERE active IS TRUE', "This vendor already has an active connection."
    )
    _unique_webhook_uuid = models.UniqueIndex('(webhook_uuid)')

    @api.constrains('base_url')
    def _check_base_url(self):
        for connection in self:
            if not connection.base_url.startswith(('http://', 'https://')):
                raise ValidationError(self.env._("The API URL must start with http:// or https://."))

    @api.depends('webhook_uuid')
    def _compute_webhook_url(self):
        for connection in self:
            connection.webhook_url = f'{connection.get_base_url()}/supplier_connector/webhook/{connection.webhook_uuid}'

    def write(self, vals):
        if vals.keys() & {'base_url', 'create_products', 'currency_id', 'partner_id'}:
            # Items skipped so far may be imported now.
            vals = {**FULL_SYNC, **vals}
        return super().write(vals)

    def copy_data(self, default=None):
        # A copy is for another vendor: archived until the vendor is changed.
        return [{**values, 'active': False, **(default or {})} for values in super().copy_data(default)]

    @api.model
    def _find_for(self, partner, company):
        return self.sudo().search(
            [('partner_id', '=', partner.commercial_partner_id.id), ('company_id', '=', company.id)], limit=1
        )

    def _get_client(self):
        self.ensure_one()
        # Buyers use the connection without being able to read its key.
        connection = self.sudo()
        return SupplierClient(connection.base_url, connection.api_key)

    def action_test_connection(self):
        self.ensure_one()
        try:
            total = self._get_client().get_products(None, 1, 0)['total']
        except SupplierError as error:
            raise UserError(str(error)) from error
        return self._notify('success', self.env._("Connected. The supplier offers %s products.", total))

    def action_sync_catalog(self):
        if not self.env.is_system() and not self.env.user.has_group('purchase.group_purchase_manager'):
            raise AccessError(self.env._("Only purchase administrators can start a catalog sync."))
        self.sudo().write(FULL_SYNC)
        self.env.ref('supplier_connector.ir_cron_sync_catalogs').sudo()._trigger()
        return self._notify('info', self.env._("Catalog sync started. Prices and stock will be updated shortly."))

    def _notify(self, notification_type, message):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'type': notification_type, 'message': message},
        }

    @api.model
    def _cron_sync_catalogs(self):
        for connection in self.search([]):
            try:
                connection._sync_catalog()
            except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY as error:
                _logger.info("Catalog sync of %s continues in the next run: %s", connection.name, error)
                self.env.cr.rollback()
            except Exception as error:
                _logger.exception("Catalog sync of %s failed", connection.name)
                self.env.cr.rollback()
                self.env['supplier.message']._log_sync(connection, self._new_sync_result(), f"Bad catalog: {error}")
                self.env['ir.cron']._commit_progress(remaining=0)

    @api.model
    def _new_sync_result(self):
        return {'updated': 0, 'created': 0, 'unmatched': [], 'errors': []}

    def _sync_catalog(self):
        """Read the catalog page by page and save each page, so that a later error can't undo the work."""
        self.ensure_one()
        connection = self.with_company(self.company_id)
        client = connection._get_client()
        updated_since = self.last_sync_at and self.last_sync_at.replace(tzinfo=UTC) - SYNC_OVERLAP
        result = self._new_sync_result()
        error = None
        while True:
            try:
                page = client.get_products(updated_since, PAGE_SIZE, connection.sync_offset)
                items, total = page['items'], page['total']
                server_time = fields.Datetime.to_datetime(page['server_time'][:19].replace('T', ' '))
            except (SupplierError, KeyError, TypeError, ValueError) as exception:
                error = str(exception)
                break
            if not connection.sync_offset:
                connection.sync_started_at = server_time
            connection._import_products(items, result)
            connection.sync_offset += len(items)
            finished = not items or connection.sync_offset >= total
            if finished:
                connection.write(
                    {'last_sync_at': connection.sync_started_at, 'sync_offset': 0, 'sync_started_at': False}
                )
            remaining = 0 if finished else total - connection.sync_offset
            time_left = self.env['ir.cron']._commit_progress(len(items), remaining=remaining)
            if finished or not time_left:
                break
        self.env['supplier.message']._log_sync(self, result, error)
        # After an error wait for the next scheduled run; "remaining" work would start another run at once.
        self.env['ir.cron']._commit_progress(remaining=0 if error else None)

    def _import_products(self, items, result):
        """Save one catalog page. A bad item is reported in `result` and doesn't stop the others."""
        PriceLine = self.env['product.supplierinfo']
        companies = [False, self.company_id.id]
        lines_by_code = PriceLine.search(
            [
                ('partner_id', '=', self.partner_id.id),
                ('product_code', 'in', [item.get('sku') for item in items]),
                ('company_id', 'in', companies),
            ]
        ).grouped('product_code')
        products_by_barcode = (
            self.env['product.product']
            .search([('barcode', 'in', [item.get('ean') for item in items]), ('company_id', 'in', companies)])
            .grouped('barcode')
        )
        for item in items:
            try:
                with self.env.cr.savepoint():
                    outcome = self._import_product(
                        item,
                        lines_by_code.get(item['sku'], PriceLine),
                        products_by_barcode.get(item.get('ean'), self.env['product.product']),
                    )
            except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
                raise
            except (ArithmeticError, KeyError, TypeError, ValueError, UserError, psycopg2.Error) as error:
                # PostgreSQL adds technical details on the next lines.
                result['errors'].append(f"{item.get('sku')}: {str(error).partition('\n')[0]}")
                continue
            if outcome == 'unmatched':
                result['unmatched'].append(item['sku'])
            elif outcome:
                result[outcome] += 1

    def _import_product(self, item, lines, product):
        if item['currency'] != self.currency_id.name:
            raise ValueError(f"price is in {item['currency']}, expected {self.currency_id.name}")
        values = {
            'price': float(item['price']),
            'delay': int(item['lead_time_days']),
            'supplier_stock': int(item['stock']),
        }
        # Quantity discounts and dated prices were agreed and entered by people: leave them alone.
        own_lines = lines.filtered(
            lambda line: (
                line.supplier_connection_id == self or (line.min_qty <= 1 and not line.date_start and not line.date_end)
            )
        )
        if own_lines:
            changed = own_lines.filtered(
                lambda line: (
                    line.currency_id != self.currency_id or any(line[name] != value for name, value in values.items())
                )
            )
            changed.write(
                {**values, 'currency_id': self.currency_id.id, 'discount': 0, 'supplier_connection_id': self.id}
            )
            return 'updated' if changed else None
        values.update(
            partner_id=self.partner_id.id,
            product_code=item['sku'],
            currency_id=self.currency_id.id,
            company_id=self.company_id.id,
            supplier_connection_id=self.id,
        )
        product = lines[:1].product_id or lines[:1].product_tmpl_id.product_variant_id or product
        if product:
            template = product.product_tmpl_id
            values['product_tmpl_id'] = template.id
            if template.product_variant_count > 1:
                values['product_id'] = product.id
            self.env['product.supplierinfo'].create(values)
            return 'updated'
        if not self.create_products:
            return 'unmatched'
        self.env['product.template'].create(
            {
                'name': item['name'],
                'barcode': item.get('ean') or False,
                'is_storable': True,
                'sale_ok': False,
                'seller_ids': [fields.Command.create(values)],
            }
        )
        return 'created'
