"""HTTP client for the supplier's API. The only supplier-specific code: replace it to connect another supplier."""

import logging

import requests
from requests.exceptions import InvalidSchema, InvalidURL, MissingSchema, ReadTimeout, RequestException

_logger = logging.getLogger(__name__)

TIMEOUT = (5, 15)  # seconds to connect, to wait for an answer


class SupplierError(Exception):
    """The supplier did not accept a request.

    `temporary` means that the same request may work later: the supplier was down, busy or answered nonsense.
    """

    def __init__(self, message, *, temporary, status=None):
        super().__init__(message)
        self.temporary = temporary
        self.status = status

    @property
    def no_answer(self):
        return self.temporary and self.status is None


class SupplierClient:
    def __init__(self, base_url, api_key):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key

    def get_products(self, updated_since, limit, offset):
        params = {'limit': limit, 'offset': offset}
        if updated_since:
            params['updated_since'] = updated_since.isoformat()
        return self._request('GET', 'products', params=params)

    def create_order(self, order):
        return self._request('POST', 'orders', json=order)

    def get_order(self, order_key):
        return self._request('GET', f'orders/{order_key}')

    def cancel_order(self, order_key):
        return self._request('POST', f'orders/{order_key}/cancel')

    def _request(self, method, path, **kwargs):
        try:
            response = requests.request(
                method,
                f'{self.base_url}/api/v1/{path}',
                headers={'X-API-Key': self.api_key},
                timeout=TIMEOUT,
                allow_redirects=False,
                **kwargs,
            )
        except (InvalidSchema, InvalidURL, MissingSchema) as error:
            raise SupplierError(str(error), temporary=False) from error
        except RequestException as error:
            # Buyers see the message on the order, so the technical details go to the log.
            _logger.info("%s %s failed: %s", method, path, error)
            message = f"Could not connect to the supplier ({type(error).__name__})"
            if isinstance(error, ReadTimeout):
                message = "The supplier did not answer in time"
            raise SupplierError(message, temporary=True) from error
        status = response.status_code
        try:
            data = response.json()
        except ValueError:
            data = None
        if 200 <= status < 300:
            if isinstance(data, dict):
                return data
            raise SupplierError("Supplier sent an unreadable answer", temporary=True, status=status)
        try:
            reason = data['detail']['message']
        except (KeyError, TypeError):
            reason = response.reason or "no details"
        raise SupplierError(f"HTTP {status}: {reason}", temporary=status == 429 or status >= 500, status=status)
