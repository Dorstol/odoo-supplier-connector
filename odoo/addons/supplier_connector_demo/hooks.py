import os
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError

# docker-compose.yml gives the supplier a webhook address with the same UUID.
WEBHOOK_UUID = '6f1c1c1e-3f0e-4c55-9d7e-2b8f6a0d4e11'
TIMEZONE = 'America/Chicago'


def post_init_hook(env):
    # The demo renames the company: never do that to a real one.
    if env['purchase.order'].search_count([], limit=1):
        raise UserError(env._("The demo installs only on an empty database, and this one already has purchase orders."))
    company = env.ref('base.main_company')
    company.write(
        {
            'name': 'Northgate Auto Parts',
            'street': '1200 Industrial Ave',
            'city': 'Springfield',
            'zip': '62701',
            'state_id': env.ref('base.state_us_14').id,
            'country_id': env.ref('base.us').id,
            'currency_id': env.ref('base.USD').id,
            'phone': '+1 555 0100',
            'email': 'office@northgate-parts.example',
        }
    )
    company.partner_id.tz = TIMEZONE
    # Named after the company before it got renamed; receipts show it ("My Company: Receipts").
    env.ref('stock.warehouse0').name = 'Main Warehouse'
    env.ref('base.user_admin').tz = TIMEZONE
    buyer = env['res.users'].create(
        {
            'name': 'Emma Collins',
            'login': 'buyer',
            'password': 'buyer',
            'email': 'emma@northgate-parts.example',
            'tz': TIMEZONE,
            'group_ids': [
                fields.Command.set([env.ref('purchase.group_purchase_user').id, env.ref('stock.group_stock_user').id])
            ],
        }
    )
    vendor = env['res.partner'].create(
        {
            'name': 'Meridian Parts Supply',
            'is_company': True,
            'supplier_rank': 1,
            'street': '88 Distribution Way',
            'city': 'Newark',
            'zip': '07114',
            'state_id': env.ref('base.state_us_25').id,
            'country_id': env.ref('base.us').id,
            'phone': '+1 555 0150',
            'email': 'orders@meridian-parts.example',
        }
    )
    env['supplier.connection'].create(
        {
            'name': 'Meridian API',
            'partner_id': vendor.id,
            'company_id': company.id,
            'currency_id': company.currency_id.id,
            'user_id': buyer.id,
            'base_url': os.environ['SUPPLIER_API_URL'],
            'api_key': os.environ['SUPPLIER_API_KEY'],
            'webhook_secret': os.environ['SUPPLIER_WEBHOOK_SECRET'],
            'webhook_uuid': WEBHOOK_UUID,
            'create_products': True,
        }
    )
    # Leave the catalog empty at first, so that "Sync Now" has something to show.
    env.ref('supplier_connector.ir_cron_sync_catalogs').nextcall = fields.Datetime.now() + timedelta(hours=1)
