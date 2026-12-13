"""Application error hierarchy and RFC 7807-style JSON error responses."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

log = logging.getLogger("nodus.errors")


class AppError(Exception):
    status_code = 400
    code = "bad_request"
    title = "Bad request"

    def __init__(self, detail: str, *, code: str | None = None, extra: dict | None = None):
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code
        self.extra = extra or {}


class NotFound(AppError):
    status_code, code, title = 404, "not_found", "Not found"


class Unauthorized(AppError):
    status_code, code, title = 401, "unauthorized", "Authentication required"


class Forbidden(AppError):
    status_code, code, title = 403, "forbidden", "Not permitted"


class Conflict(AppError):
    status_code, code, title = 409, "conflict", "Conflict"


class BusinessRuleViolation(AppError):
    status_code, code, title = 422, "business_rule", "Business rule violated"


class RateLimited(AppError):
    status_code, code, title = 429, "rate_limited", "Too many requests"


def _body(status: int, code: str, title: str, detail: str, request: Request, extra: dict | None = None):
    body = {
        "type": f"https://docs.nodus.ai/errors/{code}",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "request_id": getattr(request.state, "request_id", None),
    }
    if extra:
        body["extra"] = extra
    return JSONResponse(status_code=status, content=body)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        return _body(exc.status_code, exc.code, exc.title, exc.detail, request, exc.extra)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
        return _body(
            422, "validation_error", "Invalid request", "Request validation failed", request, {"errors": errors}
        )

    @app.exception_handler(IntegrityError)
    async def _integrity(request: Request, exc: IntegrityError):
        log.warning("integrity_error", extra={"error": str(exc.orig)[:300]})
        return _body(409, "integrity_error", "Conflict", "The change conflicts with existing data", request)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled_error")
        return _body(500, "internal_error", "Internal error", "An unexpected error occurred", request)
