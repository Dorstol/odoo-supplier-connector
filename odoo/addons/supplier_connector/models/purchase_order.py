import json
import uuid

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, format_datetime


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    has_supplier_connection = fields.Boolean(compute='_compute_has_supplier_connection')
    send_to_supplier = fields.Boolean(
        default=True, help="Send the order through the supplier's API. Turn off if you order by phone or email."
    )
    supplier_connection_id = fields.Many2one(
        'supplier.connection', readonly=True, copy=False, index='btree_not_null', ondelete='restrict'
    )
    supplier_order_key = fields.Char(
        readonly=True,
        copy=False,
        index='btree_not_null',
        help="Identifies this order at the supplier, so that a repeated request can't create a second one.",
    )
    supplier_order_number = fields.Char(string="Supplier's Number", readonly=True, copy=False)
    supplier_version = fields.Integer(readonly=True, copy=False)
    supplier_status = fields.Selection(
        [
            ('queued', "Waiting to Send"),
            ('error', "Not Sent"),
            ('received', "Received"),
            ('confirmed', "Confirmed"),
            ('shipped', "Shipped"),
            ('rejected', "Rejected"),
            ('cancelled', "Cancelled"),
        ],
        readonly=True,
        copy=False,
        index='btree_not_null',
    )
    supplier_tracking_number = fields.Char(string="Tracking Number", readonly=True, copy=False)
    supplier_message_ids = fields.One2many('supplier.message', 'order_id', readonly=True)
    supplier_message_count = fields.Integer(compute='_compute_supplier_message_count')
    supplier_info = fields.Char(compute='_compute_supplier_info')

    @api.depends('partner_id', 'company_id')
    def _compute_has_supplier_connection(self):
        for order in self:
            order.has_supplier_connection = bool(order._find_supplier_connection())

    @api.depends('supplier_message_ids')
    def _compute_supplier_message_count(self):
        for order in self:
            order.supplier_message_count = len(order.supplier_message_ids)

    @api.depends('supplier_status', 'supplier_message_ids.last_error', 'supplier_message_ids.next_attempt_at')
    def _compute_supplier_info(self):
        _ = self.env._
        for order in self:
            message = order.supplier_message_ids.filtered(lambda m: m.kind == 'order_send')[:1]
            if order.supplier_status == 'error':
                order.supplier_info = _("The supplier did not get this order. %s", message.last_error)
            elif order.supplier_status == 'queued' and message.last_error:
                order.supplier_info = _(
                    "Not sent yet, next attempt at %(time)s. %(error)s",
                    time=format_datetime(self.env, message.next_attempt_at, dt_format='short'),
                    error=message.last_error,
                )
            elif order.supplier_status == 'queued':
                order.supplier_info = _("The order is on its way to the supplier.")
            else:
                order.supplier_info = False

    def _find_supplier_connection(self):
        self.ensure_one()
        return self.env['supplier.connection']._find_for(self.partner_id, self.company_id)

    def _confirmation_error_message(self):
        error = super()._confirmation_error_message()
        connection = self.send_to_supplier and self._find_supplier_connection()
        return error or (connection and self._get_supplier_problem(connection))

    def button_approve(self, force=False):
        waiting = self.filtered(lambda order: order.state != 'purchase')
        result = super().button_approve(force=force)
        for order in waiting.filtered(lambda order: order.state == 'purchase'):
            order._send_to_supplier()
        return result

    def _send_to_supplier(self):
        self.ensure_one()
        connection = self.send_to_supplier and self._find_supplier_connection()
        if not connection or not self._get_supplier_lines():
            return
        self.write(
            {
                'supplier_connection_id': connection.id,
                'supplier_order_key': str(uuid.uuid4()),
                'supplier_status': 'queued',
            }
        )
        self.env['supplier.message']._enqueue(
            connection,
            'order_send',
            order_id=self.id,
            order_key=self.supplier_order_key,
            request_body=json.dumps(self._prepare_supplier_order(), indent=2),
        )

    def _get_supplier_lines(self):
        return self.order_line.filtered(
            lambda line: not line.display_type and line.product_id.type == 'consu' and line.product_qty > 0
        )

    def _get_supplier_problem(self, connection):
        """Why the supplier can't take this order, or None."""
        _ = self.env._
        lines = self._get_supplier_lines()
        if lines and self.currency_id != connection.currency_id:
            return _(
                "%(supplier)s takes orders in %(currency)s only. Change the currency of the order.",
                supplier=connection.partner_id.name,
                currency=connection.currency_id.name,
            )
        for line in lines:
            if not line._get_supplier_price_line():
                return _(
                    "%(product)s has no vendor product code for %(supplier)s, so the order can't be sent. Add the "
                    "code on the product's Purchase tab, or turn off \"Send to Supplier\" on the order.",
                    product=line.product_id.display_name,
                    supplier=connection.partner_id.name,
                )
            quantity = line._get_supplier_quantity()
            if float_compare(quantity, round(quantity), precision_digits=6):
                return _(
                    "%(supplier)s takes whole units only. Change the quantity of %(product)s.",
                    supplier=connection.partner_id.name,
                    product=line.product_id.display_name,
                )
        return None

    def _prepare_supplier_order(self):
        self.ensure_one()
        problem = self._get_supplier_problem(self.supplier_connection_id.sudo())
        if problem:
            raise UserError(problem)
        return {
            'client_order_id': self.supplier_order_key,
            'client_reference': self.name,
            'lines': [
                {
                    'line_ref': str(line.id),
                    'sku': line._get_supplier_price_line().product_code,
                    'quantity': round(line._get_supplier_quantity()),
                }
                for line in self._get_supplier_lines()
            ],
        }

    def _apply_supplier_order(self, data):
        self.ensure_one()
        self.write(
            {
                'supplier_order_number': data['number'],
                'supplier_status': data['status'],
                'supplier_version': data['version'],
            }
        )

    def _on_supplier_message_failed(self, message):
        self.ensure_one()
        self.supplier_status = 'error'
        self._notify_buyer(lambda _: _("Order was not sent to the supplier"), message.last_error)

    def _notify_buyer(self, get_summary, note=''):
        """Give the buyer a task, in the buyer's language."""
        self.ensure_one()
        user = self.user_id or self.supplier_connection_id.sudo().user_id or self.env.user
        self.activity_schedule(
            'mail.mail_activity_data_warning',
            user_id=user.id,
            summary=get_summary(self.with_context(lang=user.lang).env._),
            note=Markup("<p>%s</p>") % note if note else '',
        )

    def action_view_supplier_messages(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('supplier_connector.supplier_message_action')
        return {**action, 'domain': [('order_id', '=', self.id)], 'context': {}}

    def action_retry_supplier(self):
        self.ensure_one()
        self.supplier_message_ids.filtered(lambda message: message.state in ('pending', 'failed')).action_retry()
