"""HTTP client helpers for external integrations."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Callable, TypeVar

from django.conf import settings

T = TypeVar("T")


class IntegrationTimeout(TimeoutError):
    """Raised when an outbound integration call exceeds its deadline."""


class IntegrationHTTPError(RuntimeError):
    pass


def integration_timeout_seconds() -> float:
    return float(getattr(settings, "INTEGRATION_TIMEOUT_SECONDS", 30))


def run_with_timeout(fn: Callable[..., T], *args, timeout: float | None = None, **kwargs) -> T:
    """Run blocking integration I/O with a hard deadline (thread pool wrapper)."""
    seconds = integration_timeout_seconds() if timeout is None else timeout
    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(fn, *args, **kwargs)
    try:
        return future.result(timeout=seconds)
    except FuturesTimeoutError as exc:
        raise IntegrationTimeout(f"Integration call timed out after {seconds}s") from exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def http_json_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float | None = None,
) -> tuple[int, dict[str, Any]]:
    """JSON HTTP helper with timeout for outbound webhooks and OIDC discovery."""

    def _call() -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(url, data=body, method=method.upper())
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with urllib.request.urlopen(req, timeout=integration_timeout_seconds() if timeout is None else timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        if not raw:
            return status, {}
        try:
            return status, json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, {"raw": raw.decode("utf-8", errors="replace")}

    return run_with_timeout(_call)
