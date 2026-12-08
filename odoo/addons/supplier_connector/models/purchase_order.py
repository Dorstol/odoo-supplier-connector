import json
import logging
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, format_amount, format_datetime

from ..api_client import SupplierError

_logger = logging.getLogger(__name__)

# The supplier has told what it will deliver.
ANSWERED = ('confirmed', 'shipped', 'rejected')


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    has_supplier_connection = fields.Boolean(compute='_compute_has_supplier_connection')
    send_to_supplier = fields.Boolean(
        string="Send to Supplier",
        default=True,
        help="Send the order through the supplier's API. Turn off if you order by phone or email.",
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
    supplier_expected_date = fields.Date(readonly=True, copy=False)
    # When the supplier last told about the order or failed to.
    supplier_updated_at = fields.Datetime(readonly=True, copy=False)
    supplier_differs = fields.Boolean(
        string="Differs from Supplier", compute='_compute_supplier_differs', store=True, copy=False
    )
    # The open task about differences, closed when the buyer accepts them.
    supplier_activity_id = fields.Many2one('mail.activity', readonly=True, copy=False, ondelete='set null')
    supplier_message_ids = fields.One2many('supplier.message', 'order_id', readonly=True)
    # Accountants open purchase orders too, but can't read supplier messages.
    supplier_message_count = fields.Integer(compute='_compute_supplier_message_count', compute_sudo=True)
    supplier_info = fields.Char(compute='_compute_supplier_info', compute_sudo=True)
    supplier_can_retry = fields.Boolean(compute='_compute_supplier_info', compute_sudo=True)

    @api.depends('partner_id', 'company_id')
    def _compute_has_supplier_connection(self):
        for order in self:
            order.has_supplier_connection = bool(order._find_supplier_connection())

    @api.depends('supplier_message_ids')
    def _compute_supplier_message_count(self):
        for order in self:
            order.supplier_message_count = len(order.supplier_message_ids)

    @api.depends('supplier_status', 'order_line.supplier_differs')
    def _compute_supplier_differs(self):
        for order in self:
            order.supplier_differs = order.supplier_status in ANSWERED and any(
                order.order_line.mapped('supplier_differs')
            )

    @api.depends(
        'supplier_status',
        'supplier_differs',
        'state',
        'supplier_message_ids.state',
        'supplier_message_ids.last_error',
        'supplier_message_ids.next_attempt_at',
    )
    def _compute_supplier_info(self):
        """One sentence about what the buyer should know or do, and nothing when all is well."""
        _ = self.env._
        for order in self:
            message = order._get_current_supplier_messages()[:1]
            cancelling = message.kind == 'order_cancel'
            order.supplier_can_retry = message.state == 'failed' or (message.state == 'pending' and message.last_error)
            if message.state == 'failed' and cancelling:
                info = _("The supplier did not cancel this order. %s", message.last_error)
            elif message.state == 'failed':
                info = _("The supplier did not get this order. %s", message.last_error)
            elif order.supplier_can_retry:
                values = {
                    'time': format_datetime(self.env, message.next_attempt_at, dt_format='short'),
                    'error': message.last_error,
                }
                if cancelling:
                    info = _("Not cancelled at the supplier yet, next attempt at %(time)s. %(error)s", **values)
                else:
                    info = _("Not sent yet, next attempt at %(time)s. %(error)s", **values)
            elif message.state == 'pending' and cancelling:
                info = _("The cancellation is on its way to the supplier.")
            elif message.state == 'pending':
                info = _("The order is on its way to the supplier.")
            elif order.state != 'purchase':
                info = False
            elif order.supplier_status == 'cancelled':
                info = _("The supplier cancelled this order.")
            elif order.supplier_status == 'rejected' and order.supplier_differs:
                info = _("The supplier rejected this order: nothing is in stock.")
            elif order.supplier_differs:
                info = _("The supplier has other quantities or prices than this order.")
            else:
                info = False
            order.supplier_info = info

    def _get_current_supplier_messages(self):
        """Messages to the supplier about the order as it is now, newest first."""
        self.ensure_one()
        messages = self.supplier_message_ids.filtered(
            lambda message: (
                message.kind in ('order_send', 'order_cancel') and message.order_key == self.supplier_order_key
            )
        )
        # A message created in this transaction is last in the cache, whatever the model's order says.
        return messages.sorted('id', reverse=True)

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

    def button_cancel(self):
        result = super().button_cancel()
        for order in self:
            order._cancel_at_supplier()
        return result

    def button_draft(self):
        result = super().button_draft()
        # The order starts over: its next confirmation is a new order for the supplier.
        self.write(
            {
                'supplier_connection_id': False,
                'supplier_order_key': False,
                'supplier_order_number': False,
                'supplier_version': 0,
                'supplier_status': False,
                'supplier_tracking_number': False,
                'supplier_expected_date': False,
            }
        )
        self.order_line.write({'supplier_answered': False, 'supplier_confirmed_qty': 0, 'supplier_confirmed_price': 0})
        return result

    def _cancel_at_supplier(self):
        self.ensure_one()
        if not self.supplier_status or self.supplier_status in ('rejected', 'cancelled'):
            return
        unsent = self._get_current_supplier_messages().sudo().filtered(lambda m: m.state in ('pending', 'failed'))
        never_tried = unsent and not any(unsent.mapped('tried'))
        unsent.state = 'cancelled'
        if never_tried:
            self.supplier_status = 'cancelled'
            return
        # After a failed attempt the supplier may still have the order: only the answer could have been lost.
        self.env['supplier.message']._enqueue(
            self.supplier_connection_id, 'order_cancel', order_id=self.id, order_key=self.supplier_order_key
        )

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
        """Save the supplier's view of the order. Return False if it is not newer than what we have.

        The same data comes as the answer to our request, by webhook and from the hourly check, in any order and
        more than once. The version tells which one is the latest.
        """
        self.ensure_one()
        self.supplier_updated_at = fields.Datetime.now()
        self._close_answered_messages(data['status'])
        if data['version'] <= self.supplier_version:
            return False
        old_confirmation = self._get_supplier_confirmation()
        lines = {str(line.id): line for line in self.order_line}
        for item in data['lines']:
            if item['line_ref'] in lines and item['confirmed_quantity'] is not None:
                lines[item['line_ref']]._apply_supplier_line(item)
        self.write(
            {
                'supplier_order_number': data['number'],
                'supplier_status': data['status'],
                'supplier_version': data['version'],
                'supplier_tracking_number': data['tracking_number'],
            }
        )
        expected_date = fields.Date.to_date(data['expected_date'])
        if expected_date and expected_date != self.supplier_expected_date:
            self.supplier_expected_date = expected_date
            self._get_supplier_lines()._set_supplier_date(self._get_noon(expected_date))
        if data['status'] in ('confirmed', 'shipped'):
            self.acknowledged = True
        if self.state == 'purchase':
            if data['status'] == 'cancelled':
                self._notify_buyer(lambda _: _("Supplier cancelled the order"))
            elif self.supplier_differs and self._get_supplier_confirmation() != old_confirmation:
                self._notify_buyer_about_differences()
        return True

    def _close_answered_messages(self, status):
        """Any news about the order proves that the supplier has it, even if the answer to our request was lost."""
        kinds = ('order_send', 'order_cancel') if status in ('cancelled', 'rejected') else ('order_send',)
        answered = self._get_current_supplier_messages().filtered(
            lambda message: message.kind in kinds and message.state in ('pending', 'failed')
        )
        answered.sudo().write({'state': 'done', 'last_error': False})

    def _get_supplier_confirmation(self):
        return [
            (line.id, line.supplier_answered, line.supplier_confirmed_units, line.supplier_confirmed_price)
            for line in self.order_line
        ]

    def _get_noon(self, date):
        """Noon in the company's time zone, so that everyone nearby sees the same day."""
        timezone = ZoneInfo(self.company_id.partner_id.tz or 'UTC')
        return datetime.combine(date, time(12), timezone).astimezone(UTC).replace(tzinfo=None)

    def _notify_buyer_about_differences(self):
        rejected = self.supplier_status == 'rejected'
        changes = Markup("<br/>").join(
            f"{line.product_id.display_name}: "
            f"{line.product_qty:g} × {format_amount(self.env, line.price_unit_discounted, self.currency_id)} → "
            f"{line.supplier_confirmed_qty:g} × "
            f"{format_amount(self.env, line.supplier_confirmed_price, self.currency_id)}"
            for line in self.order_line.filtered('supplier_differs')
        )
        self.supplier_activity_id.filtered('active').unlink()
        self.supplier_activity_id = self._notify_buyer(
            lambda _: _("Supplier rejected the order") if rejected else _("Supplier changed the order"), changes
        )

    def action_accept_supplier_changes(self):
        """Make the order say what the supplier will deliver; the receipt follows."""
        for order in self.filtered('supplier_differs'):
            order.order_line.filtered('supplier_differs')._accept_supplier_line()
            order.supplier_activity_id.action_feedback()

    def action_refresh_supplier_order(self):
        self.ensure_one()
        try:
            self._refresh_supplier_order()
        except SupplierError as error:
            raise UserError(str(error)) from error

    def _refresh_supplier_order(self):
        self._apply_supplier_order(self.supplier_connection_id._get_client().get_order(self.supplier_order_key))

    @api.model
    def _cron_check_open_orders(self):
        """Ask about orders the supplier has been silent about for an hour: its webhooks may have been lost."""
        orders = self.search(
            [
                ('supplier_status', 'in', ('received', 'confirmed')),
                ('supplier_updated_at', '<=', fields.Datetime.now() - timedelta(hours=1)),
                ('supplier_connection_id.active', '=', True),
                ('state', '=', 'purchase'),
            ],
            order='supplier_updated_at, id',
        )
        silent = self.env['supplier.connection']
        for index, order in enumerate(orders, start=1):
            connection = order.supplier_connection_id
            if connection in silent:
                continue
            try:
                with self.env.cr.savepoint():
                    order._refresh_supplier_order()
            except Exception as error:  # noqa: BLE001 - one broken answer must not stop the check
                expected = isinstance(error, SupplierError)
                level = logging.INFO if expected else logging.WARNING
                _logger.log(level, "Could not check %s at the supplier: %s", order.name, error, exc_info=not expected)
                failed = order
                if expected and error.no_answer:
                    # Waiting for a silent supplier with every order would exceed Odoo's time limit.
                    silent |= connection
                    failed = orders.filtered(lambda order: order.supplier_connection_id == connection)
                # Someone may have changed the orders while we were waiting: write in a new transaction.
                self.env['ir.cron']._commit_progress()
                failed.supplier_updated_at = fields.Datetime.now()
            if not self.env['ir.cron']._commit_progress(1, remaining=len(orders) - index):
                break

    def _on_supplier_message_failed(self, message):
        self.ensure_one()
        if message.kind == 'order_cancel':
            self._notify_buyer(lambda _: _("Order was not cancelled at the supplier"), message.last_error)
        elif message.kind == 'order_send':
            self.supplier_status = 'error'
            self._notify_buyer(lambda _: _("Order was not sent to the supplier"), message.last_error)

    def _notify_buyer(self, get_summary, note=''):
        """Give the buyer a task, in the buyer's language."""
        self.ensure_one()
        user = self.user_id or self.supplier_connection_id.sudo().user_id or self.env.user
        return self.activity_schedule(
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
        self._get_current_supplier_messages()[:1].action_retry()
