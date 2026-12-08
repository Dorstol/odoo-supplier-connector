from __future__ import annotations

import hashlib
import hmac
from typing import Annotated

from beartype import beartype
from fastapi import Security
from fastapi.security import APIKeyHeader

from src.core.config import settings
from src.core.exceptions import AppException


class InvalidApiKey(AppException):
    status_code = 401
    code = "INVALID_API_KEY"


@beartype
def hash_key(key: str) -> str:
    # API keys are long random strings, so a plain hash is enough: there is nothing to guess.
    return hashlib.sha256(key.encode()).hexdigest()


client_key_header = APIKeyHeader(name="X-API-Key", scheme_name="Client key", auto_error=False)
admin_key_header = APIKeyHeader(name="X-Admin-Key", scheme_name="Admin key", auto_error=False)


async def require_admin(key: Annotated[str | None, Security(admin_key_header)]) -> None:
    if not hmac.compare_digest((key or "").encode(), settings.supplier_admin_key.encode()):
        raise InvalidApiKey("Missing or wrong X-Admin-Key")
