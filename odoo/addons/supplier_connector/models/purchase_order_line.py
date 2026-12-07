from odoo import models


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    def _get_supplier_price_line(self):
        """The vendor's price line with the code to order by: the variant's own line first, then the catalog's."""
        self.ensure_one()
        order = self.order_id
        lines = self.product_id.sudo().seller_ids.filtered(
            lambda line: (
                line.product_code
                and line.partner_id.commercial_partner_id == order.partner_id.commercial_partner_id
                and line.company_id in (order.company_id, order.company_id.browse())
                and line.product_id in (self.product_id, self.product_id.browse())
            )
        )
        return lines.sorted(lambda line: (not line.product_id, not line.supplier_connection_id, line.sequence))[:1]

    def _get_supplier_quantity(self):
        """The ordered quantity in the supplier's unit."""
        self.ensure_one()
        return self.product_uom_id._compute_quantity(
            self.product_qty, self._get_supplier_price_line().product_uom_id, round=False
        )
