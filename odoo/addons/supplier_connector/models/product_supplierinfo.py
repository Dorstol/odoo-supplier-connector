from odoo import fields, models


class ProductSupplierinfo(models.Model):
    _inherit = 'product.supplierinfo'

    supplier_connection_id = fields.Many2one(
        'supplier.connection',
        readonly=True,
        copy=False,
        index='btree_not_null',
        ondelete='set null',
        help="Price, lead time and stock on this line come from the supplier's catalog.",
    )
    supplier_stock = fields.Integer(readonly=True, copy=False, help="What the supplier had at the last catalog sync.")
