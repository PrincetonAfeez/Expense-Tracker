"""Per-request context helpers (org, user, request id)."""

from __future__ import annotations

import contextvars

# Populated by RequestIDMiddleware and read by AuditLog's field defaults so that
# audit rows created deep in the service layer are correlated to the request
# without threading `request` through every call.
_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
_client_ip: contextvars.ContextVar[str] = contextvars.ContextVar("client_ip", default="")


def set_request_context(request_id: str, client_ip: str) -> None:
    _request_id.set(request_id or "")
    _client_ip.set(client_ip or "")


def clear_request_context() -> None:
    _request_id.set("")
    _client_ip.set("")


def get_request_id() -> str:
    return _request_id.get()


def get_client_ip() -> str:
    return _client_ip.get()
