import json
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from ..api_client import SupplierError

_logger = logging.getLogger(__name__)

# Minutes to wait after the 1st, 2nd, ... failed attempt: 10 attempts in about 16 hours.
RETRY_MINUTES = [1, 2, 5, 15, 30, 60, 120, 240, 480]
KEEP_DAYS = 90
# How many SKUs to name in a journal note.
MAX_LISTED = 20


class SupplierMessage(models.Model):
    """Everything exchanged with suppliers: a queue of work to do and a journal of what was done.

    A message is saved in the same transaction as the change that caused it, for example the confirmation of a
    purchase order. So there is no confirmed order without a message, and no message about an order that was
    rolled back. A scheduled action then does the slow and unreliable part, talking to the supplier.
    """

    _name = 'supplier.message'
    _description = "Supplier Message"
    _order = 'id desc'

    connection_id = fields.Many2one('supplier.connection', required=True, readonly=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='connection_id.company_id', store=True)
    order_id = fields.Many2one('purchase.order', readonly=True, index='btree_not_null', ondelete='set null')
    # The order's key when the message was made. The order gets a new key if it is cancelled and confirmed again.
    order_key = fields.Char(readonly=True)
    event_id = fields.Char(readonly=True, help="The supplier's ID of a webhook event, the same when it is sent again.")
    kind = fields.Selection(
        [
            ('order_send', "Send order"),
            ('order_cancel', "Cancel order"),
            ('webhook', "Update from supplier"),
            ('catalog_sync', "Catalog sync"),
        ],
        required=True,
        readonly=True,
    )
    state = fields.Selection(
        [
            ('pending', "Pending"),
            ('done', "Done"),
            ('failed', "Failed"),
            ('ignored', "Ignored"),
            ('cancelled', "Cancelled"),
        ],
        required=True,
        readonly=True,
        default='pending',
        index=True,
    )
    attempts = fields.Integer(readonly=True)
    # Unlike `attempts`, never reset: once tried, the supplier may have the message.
    tried = fields.Boolean(readonly=True)
    next_attempt_at = fields.Datetime(string="Next Attempt", readonly=True)
    last_error = fields.Text(readonly=True)
    note = fields.Text(readonly=True)
    request_body = fields.Text(string="Request", readonly=True)
    response_body = fields.Text(string="Response", readonly=True)

    _unique_event = models.UniqueIndex('(connection_id, event_id) WHERE event_id IS NOT NULL')

    @api.depends('kind', 'order_id.name')
    def _compute_display_name(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for message in self:
            message.display_name = ' '.join(filter(None, [kinds.get(message.kind), message.order_id.name]))

    @api.model
    def _enqueue(self, connection, kind, **values):
        now = fields.Datetime.now()
        self._trigger_queue(now)
        return self.sudo().create({'connection_id': connection.id, 'kind': kind, 'next_attempt_at': now, **values})

    @api.model
    def _save_event(self, connection, event_id, order_key, event):
        """Queue a webhook event once. If two copies come at the same moment, the unique index refuses one of them;
        the supplier then sends it again and finds it saved.
        """
        if not self.sudo().search_count([('connection_id', '=', connection.id), ('event_id', '=', event_id)], limit=1):
            body = json.dumps(event, indent=2)
            self._enqueue(connection, 'webhook', event_id=event_id, order_key=order_key, request_body=body)

    @api.model
    def _trigger_queue(self, at):
        self.env.ref('supplier_connector.ir_cron_process_queue').sudo()._trigger(at)

    @api.model
    def _process_queue(self):
        """Process due messages, oldest first, and save the result of each before the next one."""
        due = self.search(
            [
                ('state', '=', 'pending'),
                ('next_attempt_at', '<=', fields.Datetime.now()),
                ('connection_id.active', '=', True),
            ],
            order='id',
        )
        # Start each message in a fresh transaction, so that the lock below sees what users have just changed.
        self.env['ir.cron']._commit_progress(remaining=len(due))
        for index, message in enumerate(due, start=1):
            message._run()
            if not self.env['ir.cron']._commit_progress(1, remaining=len(due) - index):
                break

    def _run(self):
        """Work on one message. Whatever goes wrong here, the others get their turn."""
        self.ensure_one()
        try:
            if self._start_attempt():
                self._process()
                # Send the changes to the database now, while errors are still caught.
                self.env.flush_all()
        except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY as error:
            # Someone changed the same order at the same moment. The supplier may already have our request, but
            # repeating it is safe: the order key is the same.
            _logger.info("Supplier message %s will be repeated: %s", self.id, error)
            self.env.cr.rollback()
            self._trigger_queue(fields.Datetime.now() + timedelta(minutes=1))
        except Exception:
            _logger.exception("The result of supplier message %s could not be saved", self.id)
            self.env.cr.rollback()
            self.next_attempt_at = fields.Datetime.now() + timedelta(hours=1)
            self._trigger_queue(self.next_attempt_at)

    def _start_attempt(self):
        """Count the attempt and save that before talking to the supplier.

        If the server stops in the middle of the request, nobody knows whether the supplier got the order. The saved
        mark tells that it might have, so cancelling the purchase order will then also cancel it at the supplier.
        """
        self.ensure_one()
        if not self._lock_if_ready():
            return False
        if self.kind == 'order_send' and not self.tried:
            self._reuse_order_not_cancelled()
        self.write({'attempts': self.attempts + 1, 'tried': True})
        self.env['ir.cron']._commit_progress()
        return self._lock_if_ready()

    def _lock_if_ready(self):
        # A locked row means that a user is changing the message right now, for example cancelling the order.
        return (
            self.try_lock_for_update()
            and self.state == 'pending'
            and self.next_attempt_at <= fields.Datetime.now()
            and self.connection_id.active
            and not self._is_waiting_for_cancellation()
        )

    def _is_waiting_for_cancellation(self):
        """An order confirmed again is sent after its old version is cancelled, which frees the supplier's stock."""
        return self.kind == 'order_send' and bool(
            self.search_count(
                [
                    ('order_id', '=', self.order_id.id),
                    ('kind', '=', 'order_cancel'),
                    ('state', '=', 'pending'),
                    ('id', '<', self.id),
                ],
                limit=1,
            )
        )

    def _reuse_order_not_cancelled(self):
        """Don't order twice if the supplier refused to cancel the order's earlier version, say because it's shipped.

        That version will be delivered. Sent with its key, this message brings back the order the supplier has.
        """
        refused = self.search(
            [
                ('order_id', '=', self.order_id.id),
                ('connection_id', '=', self.connection_id.id),
                ('kind', '=', 'order_cancel'),
                ('state', '=', 'failed'),
                ('id', '<', self.id),
            ]
        )
        if not refused:
            return
        key = refused[0].order_key
        self.write(
            {
                'order_key': key,
                'request_body': json.dumps({**json.loads(self.request_body), 'client_order_id': key}, indent=2),
                'note': self.env._("The supplier did not cancel the earlier order, so it was not ordered again."),
            }
        )
        self.order_id.supplier_order_key = key
        refused.state = 'cancelled'

    def _process(self):
        try:
            with self.env.cr.savepoint():
                values = getattr(self, f'_process_{self.kind}')()
        except SupplierError as error:
            self._register_failure(str(error), temporary=error.temporary)
            if error.no_answer:
                self._postpone_others()
        except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
            raise
        except Exception as error:  # noqa: BLE001 - one broken message must not stop the queue
            _logger.exception("Supplier message %s failed", self.id)
            self._register_failure(f"{type(error).__name__}: {error}", temporary=True)
        else:
            self.write({'state': 'done', 'last_error': False, **values})

    def _register_failure(self, error, *, temporary):
        if temporary and self.attempts <= len(RETRY_MINUTES):
            next_attempt_at = fields.Datetime.now() + timedelta(minutes=RETRY_MINUTES[self.attempts - 1])
            self.write({'last_error': error, 'next_attempt_at': next_attempt_at})
            self._trigger_queue(next_attempt_at)
        else:
            self.write({'last_error': error, 'state': 'failed'})
            if self.order_id:
                self.order_id._on_supplier_message_failed(self)

    def _postpone_others(self):
        """Ask a silent supplier once per run. Waiting for it with every message would take longer than Odoo lets a
        scheduled action run, and then Odoo restarts.
        """
        now = fields.Datetime.now()
        others = self.search(
            [
                ('connection_id', '=', self.connection_id.id),
                ('kind', 'in', ('order_send', 'order_cancel')),
                ('state', '=', 'pending'),
                ('next_attempt_at', '<=', now),
            ]
        )
        if others:
            others.next_attempt_at = now + timedelta(minutes=1)
            self._trigger_queue(now + timedelta(minutes=1))

    def _process_order_send(self):
        client = self.connection_id._get_client()
        try:
            data = client.create_order(json.loads(self.request_body))
        except SupplierError as error:
            if error.status != 409:
                raise
            # The supplier got an earlier attempt, and the order was edited since. What it has is what counts:
            # take it, and the order will show the difference.
            data = client.get_order(self.order_key)
        self.order_id._apply_supplier_order(data)
        return {'response_body': json.dumps(data, indent=2)}

    def _process_order_cancel(self):
        order = self.order_id
        is_current = order.supplier_order_key == self.order_key
        try:
            data = self.connection_id._get_client().cancel_order(self.order_key)
        except SupplierError as error:
            if error.status != 404:
                raise
            if is_current:
                order.supplier_status = 'cancelled'
            return {'note': self.env._("The supplier never got this order, there is nothing to cancel.")}
        if is_current:
            order._apply_supplier_order(data)
        return {'response_body': json.dumps(data, indent=2)}

    def _process_webhook(self):
        order = self.env['purchase.order'].search(
            [('supplier_order_key', '=', self.order_key), ('supplier_connection_id', '=', self.connection_id.id)]
        )
        if not order:
            return {'state': 'ignored', 'note': self.env._("No purchase order waits for this update.")}
        if not order._apply_supplier_order(json.loads(self.request_body)['order']):
            note = self.env._("The purchase order already has this or a newer update.")
            return {'state': 'ignored', 'order_id': order.id, 'note': note}
        return {'order_id': order.id}

    def action_retry(self):
        """Try again now. For a failed message the attempts start over."""
        self.check_access('read')
        for message in self.sudo():
            if message.state not in ('pending', 'failed') or message.kind == 'catalog_sync':
                raise UserError(self.env._("There is nothing to retry."))
            values = {'next_attempt_at': fields.Datetime.now()}
            if message.state == 'failed':
                values.update(state='pending', attempts=0)
            if message.kind == 'order_send':
                if message.order_id.state != 'purchase' or message.order_id.supplier_order_key != message.order_key:
                    raise UserError(self.env._("This order was cancelled or confirmed again, so it can't be sent."))
                # Take the order as it is now: the reason of the failure was probably fixed there.
                values['request_body'] = json.dumps(message.order_id._prepare_supplier_order(), indent=2)
                message.order_id.supplier_status = 'queued'
            message.write(values)
        self._trigger_queue(fields.Datetime.now())

    @api.autovacuum
    def _gc_messages(self):
        limit = fields.Datetime.now() - timedelta(days=KEEP_DAYS)
        self.search([('state', 'in', ('done', 'ignored', 'cancelled')), ('write_date', '<', limit)]).unlink()

    @api.model
    def _log_sync(self, connection, result, error):
        """Add a journal row if the sync did something or failed. Repeated failures share one row."""
        _ = self.env._
        notes = []
        if result['updated']:
            notes.append(_("%s updated", result['updated']))
        if result['created']:
            notes.append(_("%s created", result['created']))
        if unmatched := result['unmatched']:
            skus = ', '.join(unmatched[:MAX_LISTED]) + (', ...' if len(unmatched) > MAX_LISTED else '')
            notes.append(_("%(count)s not matched: %(skus)s", count=len(unmatched), skus=skus))
        values = {
            'state': 'failed' if error else 'done',
            'attempts': 1,
            'note': '\n'.join(notes),
            'last_error': '\n'.join(filter(None, [error, *result['errors'][:MAX_LISTED]])),
        }
        if not values['note'] and not values['last_error']:
            return
        last = self.search([('connection_id', '=', connection.id), ('kind', '=', 'catalog_sync')], limit=1)
        if error and not values['note'] and last.state == 'failed':
            last.write({'attempts': last.attempts + 1, 'last_error': values['last_error']})
        else:
            self.create({'connection_id': connection.id, 'kind': 'catalog_sync', **values})
