"""Shared HTTP error contract and request correlation for legacy and v1 routes."""
from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from trade_view.server.utils import redact_sensitive, redact_text, to_jsonable

LOGGER = logging.getLogger(__name__)
_REQUEST_ID = re.compile(r'^[A-Za-z0-9._-]{1,80}$')


def error_response(request: Request, status_code: int, code: str, message: str,
                   details: Any = None, headers: dict[str, str] | None = None) -> JSONResponse:
    request_id = getattr(request.state, 'request_id', uuid.uuid4().hex)
    response_headers = dict(headers or {})
    response_headers['X-Request-ID'] = request_id
    return JSONResponse(status_code=status_code, headers=response_headers, content={
        'ok': False,
        'error': {'code': code, 'message': redact_text(message), 'details': to_jsonable(redact_sensitive(details))},
        'request_id': request_id,
    })


def install_api_contract(app: FastAPI) -> None:
    @app.middleware('http')
    async def request_correlation(request: Request, call_next):
        candidate = request.headers.get('X-Request-ID', '')
        request.state.request_id = candidate if _REQUEST_ID.fullmatch(candidate) else uuid.uuid4().hex
        response = await call_next(request)
        response.headers['X-Request-ID'] = request.state.request_id
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        message = exc.detail if isinstance(exc.detail, str) else 'Request failed'
        return error_response(request, exc.status_code, f'http_{exc.status_code}', message,
                              exc.detail if not isinstance(exc.detail, str) else None, exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never echo invalid input values: those can contain tokens or paths.
        details = [{'location': list(item.get('loc', ())), 'type': item.get('type'),
                    'message': redact_text(item.get('msg', 'Invalid value'))} for item in exc.errors()]
        return error_response(request, 422, 'validation_error', 'Request validation failed', details)

    @app.exception_handler(ValueError)
    async def business_validation_error(request: Request, exc: ValueError):
        return error_response(request, 400, 'invalid_request', redact_text(str(exc)))

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        LOGGER.error('Request %s failed (%s): %s', getattr(request.state, 'request_id', ''),
                     type(exc).__name__, redact_text(str(exc)))
        return error_response(request, 500, 'internal_error', 'Internal server error; use request_id for diagnostics')
