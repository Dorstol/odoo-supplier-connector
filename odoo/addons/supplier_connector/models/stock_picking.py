from odoo import fields, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    supplier_tracking_number = fields.Char(related='purchase_id.supplier_tracking_number')
