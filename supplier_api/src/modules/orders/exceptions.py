from __future__ import annotations

from src.core.exceptions import AppException


class OrderNotFound(AppException):
    status_code = 404
    code = "ORDER_NOT_FOUND"


class OrderAlreadyExists(AppException):
    status_code = 409
    code = "ORDER_ALREADY_EXISTS"


class OrderAlreadyShipped(AppException):
    status_code = 409
    code = "ORDER_ALREADY_SHIPPED"


class UnknownSku(AppException):
    status_code = 422
    code = "UNKNOWN_SKU"
