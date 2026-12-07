from __future__ import annotations

from src.core.exceptions import AppException


class ProductNotFound(AppException):
    status_code = 404
    code = "PRODUCT_NOT_FOUND"
