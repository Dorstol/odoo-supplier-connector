from odoo import api, fields, models
from odoo.tools import float_compare


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    supplier_stock = fields.Float(
        string="Vendor Stock",
        compute='_compute_supplier_stock',
        digits='Product Unit',
        help="What the supplier had at the last catalog sync, in the unit of this line.",
    )
    supplier_answered = fields.Boolean(readonly=True, copy=False)
    supplier_confirmed_qty = fields.Float(string="Confirmed", readonly=True, copy=False, digits='Product Unit')
    # The same in the supplier's unit, exactly as the supplier told it: 20 pieces are only about 1.67 dozen.
    supplier_confirmed_units = fields.Integer(readonly=True, copy=False)
    supplier_confirmed_price = fields.Float(
        string="Confirmed Price", readonly=True, copy=False, min_display_digits='Product Price'
    )
    supplier_differs = fields.Boolean(compute='_compute_supplier_differs')

    @api.depends('product_id.seller_ids.supplier_stock', 'product_uom_id', 'order_id.partner_id', 'order_id.company_id')
    def _compute_supplier_stock(self):
        for line in self:
            price_line = line._get_supplier_price_line()
            line.supplier_stock = price_line.product_uom_id._compute_quantity(
                price_line.supplier_stock, line.product_uom_id, rounding_method='DOWN'
            )

    @api.depends(
        'display_type',
        'product_id.type',
        'product_qty',
        'price_unit_discounted',
        'supplier_answered',
        'supplier_confirmed_qty',
        'supplier_confirmed_price',
    )
    def _compute_supplier_differs(self):
        """Whether the supplier has something else than this line says, no matter who changed it."""
        price_digits = self.env['decimal.precision'].precision_get('Product Price')
        for line in self:
            if line.display_type or line.product_id.type != 'consu':
                line.supplier_differs = False
                continue
            # A line added after sending has no answer: the supplier delivers none of it.
            confirmed = line.supplier_confirmed_qty if line.supplier_answered else 0
            other_price = float_compare(
                line.price_unit_discounted, line.supplier_confirmed_price, precision_digits=price_digits
            )
            line.supplier_differs = line.product_uom_id.compare(line.product_qty, confirmed) or (
                confirmed and other_price
            )

    def _get_supplier_price_line(self):
        """The vendor's price line with the code to order by: the variant's own line first, then the catalog's."""
        self.ensure_one()
        order = self.order_id
        lines = self.product_id.sudo().seller_ids.filtered(
            lambda line: (
                line.product_code
                and line.partner_id.commercial_partner_id == order.partner_id.commercial_partner_id
                and line.company_id in (order.company_id, order.company_id.browse())
                and line.product_id._origin in (self.product_id._origin, self.product_id.browse())
            )
        )
        return lines.sorted(lambda line: (not line.product_id, not line.supplier_connection_id, line.sequence))[:1]

    def _get_supplier_quantity(self):
        """The ordered quantity in the supplier's unit."""
        self.ensure_one()
        return self.product_uom_id._compute_quantity(
            self.product_qty, self._get_supplier_price_line().product_uom_id, round=False
        )

    def _apply_supplier_line(self, data):
        self.ensure_one()
        unit = self._get_supplier_price_line().product_uom_id or self.product_uom_id
        self.write(
            {
                'supplier_answered': True,
                'supplier_confirmed_units': data['confirmed_quantity'],
                'supplier_confirmed_qty': unit._compute_quantity(
                    data['confirmed_quantity'], self.product_uom_id, round=False
                ),
                'supplier_confirmed_price': unit._compute_price(float(data['price']), self.product_uom_id),
            }
        )

    def _accept_supplier_line(self):
        for line in self:
            if line.supplier_answered:
                line._switch_to_supplier_unit_if_needed()
            values = {
                'product_qty': line.supplier_confirmed_qty if line.supplier_answered else 0,
                # Odoo recomputes the date from the lead time when the quantity changes; keep the supplier's one.
                'date_planned': line.date_planned,
            }
            if values['product_qty']:
                values.update(price_unit=line.supplier_confirmed_price, discount=0)
            line.write(values)

    def _switch_to_supplier_unit_if_needed(self):
        """Count in the supplier's unit if the confirmed quantity can't be told exactly in the line's unit."""
        unit = self._get_supplier_price_line().product_uom_id
        exact = unit._compute_quantity(self.supplier_confirmed_units, self.product_uom_id, round=False)
        if not float_compare(exact, self.supplier_confirmed_qty, precision_digits=6):
            return
        price = self.product_uom_id._compute_price(self.supplier_confirmed_price, unit)
        # The same quantity in the other unit first: Odoo updates the receipt by comparing plain numbers.
        self.write(
            {
                'product_uom_id': unit.id,
                'product_qty': self.product_uom_id._compute_quantity(self.product_qty, unit),
                'price_unit': price,
                'discount': 0,
                'date_planned': self.date_planned,
                'supplier_confirmed_qty': self.supplier_confirmed_units,
                'supplier_confirmed_price': price,
            }
        )

    def _set_supplier_date(self, date):
        for line in self:
            line.date_planned = date
            # Odoo moves only the deadline of the receipt; the warehouse plans by the scheduled date.
            line.move_ids.filtered(lambda move: move.state not in ('done', 'cancel')).date = date
