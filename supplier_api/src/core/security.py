from __future__ import annotations

import hashlib
import hmac
from typing import Annotated

from beartype import beartype
from fastapi import Header

from src.core.config import settings
from src.core.exceptions import AppException


class InvalidApiKey(AppException):
    status_code = 401
    code = "INVALID_API_KEY"


@beartype
def hash_key(key: str) -> str:
    # API keys are long random strings, so a plain hash is enough: there is nothing to guess.
    return hashlib.sha256(key.encode()).hexdigest()


async def require_admin(x_admin_key: Annotated[str, Header()] = "") -> None:
    if not hmac.compare_digest(x_admin_key.encode(), settings.supplier_admin_key.encode()):
        raise InvalidApiKey("Missing or wrong X-Admin-Key")
