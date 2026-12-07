from odoo import api, fields, models

# How many SKUs to name in a journal note.
MAX_LISTED = 20


class SupplierMessage(models.Model):
    """Everything exchanged with suppliers."""

    _name = 'supplier.message'
    _description = "Supplier Message"
    _order = 'id desc'

    connection_id = fields.Many2one('supplier.connection', required=True, readonly=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='connection_id.company_id', store=True)
    kind = fields.Selection([('catalog_sync', "Catalog sync")], required=True, readonly=True)
    state = fields.Selection(
        [
            ('pending', "Pending"),
            ('done', "Done"),
            ('failed', "Failed"),
        ],
        required=True,
        readonly=True,
        default='pending',
        index=True,
    )
    attempts = fields.Integer(readonly=True)
    last_error = fields.Text(readonly=True)
    note = fields.Text(readonly=True)

    @api.depends('kind')
    def _compute_display_name(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for message in self:
            message.display_name = kinds.get(message.kind)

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
