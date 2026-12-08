import hashlib
import hmac
import json
import time

from odoo import http
from odoo.http import request

MAX_BODY_SIZE = 1024 * 1024
MAX_AGE_SECONDS = 300


def sign(secret, timestamp, body):
    """The timestamp is signed too: an old request can't be sent again with a new time."""
    return 'sha256=' + hmac.new(secret.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest()


class SupplierWebhook(http.Controller):
    @http.route(
        '/supplier_connector/webhook/<string:webhook_uuid>',
        type='http',
        auth='public',
        methods=['POST'],
        csrf=False,
        save_session=False,
        max_content_length=MAX_BODY_SIZE,
    )
    def receive(self, webhook_uuid):
        """Check and save the event, then answer: the supplier must not wait while the order is updated."""
        connection = request.env['supplier.connection'].sudo().search([('webhook_uuid', '=', webhook_uuid)])
        if not connection:
            return self._answer(404, "unknown connection")
        body = request.httprequest.get_data()
        if not self._is_signed(connection.webhook_secret, request.httprequest.headers, body):
            return self._answer(401, "wrong signature or timestamp")
        try:
            event = json.loads(body)
            event_id, event_type = str(event['event_id']), event['type']
            order_key = str(event['order']['client_order_id']) if event_type == 'order.updated' else None
        except (KeyError, TypeError, ValueError):
            return self._answer(400, "unreadable event")
        if order_key:
            request.env['supplier.message']._save_event(connection, event_id, order_key, event)
        return self._answer(200, "ok")

    def _is_signed(self, secret, headers, body):
        timestamp = headers.get('X-Supplier-Timestamp', '')
        # As bytes: compare_digest refuses text with non-ASCII characters.
        if not hmac.compare_digest(
            sign(secret, timestamp, body).encode(), headers.get('X-Supplier-Signature', '').encode()
        ):
            return False
        return timestamp.isdecimal() and abs(time.time() - int(timestamp)) <= MAX_AGE_SECONDS

    def _answer(self, status, message):
        return request.make_json_response({'message': message}, status=status)
