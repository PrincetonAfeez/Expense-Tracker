"""HTTP middleware for request context, auth, and security."""

from __future__ import annotations

import hashlib
import json
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render

IDEMPOTENCY_PROCESSING = 0
IDEMPOTENCY_STALE_MINUTES = 5


def client_ip(request) -> str:
    """Resolve client IP, trusting X-Forwarded-For only from configured proxies."""
    remote = request.META.get("REMOTE_ADDR", "")
    trusted = getattr(settings, "TRUSTED_PROXY_IPS", [])
    if remote in trusted:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return remote


class LoginRateLimitMiddleware:
    """Brute-force protection for interactive credential entry.

    Django's DRF throttles only cover ``/api/`` views, leaving the session
    login/signup pages unthrottled. This middleware counts failed attempts per
    (client IP, submitted username) in the shared cache and returns HTTP 429
    once the window limit is exceeded. Successful logins reset the counter.

    Use a shared cache (REDIS_URL) in production so the limit holds across
    workers; with the per-process LocMemCache it is best-effort per worker.
    """

    PROTECTED_PATHS = ("/login/", "/signup/", "/sso/login/", "/password-reset/")
    GUEST_SETTLE_PREFIX = "/settle/"

    def __init__(self, get_response):
        self.get_response = get_response
        self.max_attempts = getattr(settings, "LOGIN_RATELIMIT_MAX_ATTEMPTS", 10)
        self.window = getattr(settings, "LOGIN_RATELIMIT_WINDOW_SECONDS", 900)

    def _keys(self, request):
        ip = client_ip(request)
        username = (request.POST.get("username") or request.POST.get("email") or "").strip().lower()
        digest = hashlib.sha256(f"{ip}|{username}".encode()).hexdigest()
        return f"loginlimit:{digest}"

    def _too_many(self, request):
        payload = {
            "code": "rate_limited",
            "message": "Too many attempts. Please wait and try again.",
            "fields": {},
            "request_id": getattr(request, "request_id", ""),
        }
        if request.path.startswith("/api/"):
            return JsonResponse(payload, status=429)
        template = "registration/login.html"
        if "signup" in request.path:
            template = "registration/signup.html"
        elif "password-reset" in request.path:
            template = "registration/password_reset_form.html"
        return render(
            request,
            template,
            {"error": payload["message"]},
            status=429,
        )

    def __call__(self, request):
        is_protected = request.method == "POST" and any(request.path == p for p in self.PROTECTED_PATHS)
        is_guest_settle = request.method == "POST" and request.path.startswith(self.GUEST_SETTLE_PREFIX)
        if not is_protected and not is_guest_settle:
            return self.get_response(request)

        if is_guest_settle:
            key = f"guestsettle:{client_ip(request)}:{request.path.rstrip('/')}"
        else:
            key = self._keys(request)
        attempts = cache.get(key, 0)
        if attempts >= self.max_attempts:
            return self._too_many(request)

        response = self.get_response(request)
        # A redirect (302) from a login/signup POST means success; anything else
        # (re-rendered form with errors) counts as a failed attempt.
        if 200 <= response.status_code < 300 or response.status_code >= 500:
            cache.set(key, attempts + 1, self.window)
        elif 300 <= response.status_code < 400:
            cache.delete(key)
        return response


class SecurityHeadersMiddleware:
    """Adds a Content-Security-Policy and related headers.

    The app surface gets a strict policy (no inline script/style). The Django
    admin needs inline script/style to function, so it gets a scoped, relaxed
    policy instead of weakening the whole site.
    """

    APP_CSP = (
        "default-src 'self'; "
        "script-src 'self' https://unpkg.com; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    ADMIN_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        csp = self.ADMIN_CSP if request.path.startswith("/admin/") else self.APP_CSP
        response.setdefault("Content-Security-Policy", csp)
        response.setdefault("Referrer-Policy", "same-origin")
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        return response


class RequestIDMiddleware:
    """Attach an X-Request-ID to every request/response for log correlation."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from apps.core.request_context import clear_request_context, set_request_context

        request_id = request.META.get("HTTP_X_REQUEST_ID") or uuid.uuid4().hex
        request.request_id = request_id
        set_request_context(request_id, client_ip(request))
        try:
            response = self.get_response(request)
        finally:
            clear_request_context()
        response["X-Request-ID"] = request_id
        return response


class IdempotencyMiddleware:
    """Request-level idempotency for API side-effect writes.

    When an authenticated client sends ``Idempotency-Key`` on a mutating
    ``/api/`` request, the first response is stored and replayed on retry. A
    replay with the same key but a different body payload returns 409.
    """

    MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
    # Endpoints whose responses carry one-time secrets must never be cached or
    # replayed (a replay would re-expose the secret and break "shown once").
    NO_STORE_PATH_MARKERS = ("/api-tokens/", "/marketplace/")

    def __init__(self, get_response):
        self.get_response = get_response

    def _no_store(self, request, response) -> bool:
        if response.get("X-Idempotency-Store", "").lower() == "off":
            return True
        return any(marker in request.path for marker in self.NO_STORE_PATH_MARKERS)

    def _resolve_user_id(self, request) -> int | None:
        user = getattr(request, "user", None)
        if getattr(user, "is_authenticated", False):
            return user.id
        session_uid = getattr(getattr(request, "session", None), "get", lambda _k: None)("_auth_user_id")
        if session_uid:
            return int(session_uid)
        from rest_framework import authentication as drf_auth

        from apps.core.models import APIToken

        header = drf_auth.get_authorization_header(request).split()
        if header and header[0].lower() == b"api-key" and len(header) == 2:
            raw_key = header[1].decode("utf-8", errors="ignore")
            token = APIToken.objects.filter(hashed_key=APIToken.hash_key(raw_key), revoked_at__isnull=True).first()
            if token is not None:
                return token.user_id
        return None

    def __call__(self, request):
        key = request.META.get("HTTP_IDEMPOTENCY_KEY")
        if not key or request.method not in self.MUTATING or not request.path.startswith("/api/"):
            return self.get_response(request)

        user_id = self._resolve_user_id(request)
        if user_id is None:
            return JsonResponse(
                {
                    "code": "unauthorized",
                    "message": "Idempotency-Key requires an authenticated request.",
                    "fields": {},
                    "request_id": getattr(request, "request_id", ""),
                },
                status=401,
            )
        fingerprint = hashlib.sha256(request.body or b"").hexdigest()

        from datetime import timedelta

        from django.utils import timezone

        from apps.core.models import IdempotencyRecord

        def _is_stale(record) -> bool:
            return timezone.now() - record.updated_at > timedelta(minutes=IDEMPOTENCY_STALE_MINUTES)

        conflict = JsonResponse(
            {
                "code": "conflict",
                "message": "Idempotency-Key reused with a different payload.",
                "fields": {},
                "request_id": getattr(request, "request_id", ""),
            },
            status=409,
        )
        in_flight = JsonResponse(
            {
                "code": "conflict",
                "message": "A request with this Idempotency-Key is already in progress.",
                "fields": {},
                "request_id": getattr(request, "request_id", ""),
            },
            status=409,
        )

        record = None
        try:
            with transaction.atomic():
                record = (
                    IdempotencyRecord.objects.select_for_update()
                    .filter(user_id=user_id, method=request.method, path=request.path, key=key)
                    .first()
                )
                if record is not None:
                    if record.request_fingerprint != fingerprint:
                        return conflict
                    if record.response_status == IDEMPOTENCY_PROCESSING:
                        if _is_stale(record):
                            record.delete()
                        else:
                            return in_flight
                    else:
                        return self._replay(record)
                record = IdempotencyRecord.objects.create(
                    user_id=user_id,
                    method=request.method,
                    path=request.path,
                    key=key,
                    request_fingerprint=fingerprint,
                    response_status=IDEMPOTENCY_PROCESSING,
                    response_body={},
                )
        except IntegrityError:
            existing = IdempotencyRecord.objects.filter(
                user_id=user_id, method=request.method, path=request.path, key=key
            ).first()
            if existing is None:
                return in_flight
            if existing.request_fingerprint != fingerprint:
                return conflict
            if existing.response_status == IDEMPOTENCY_PROCESSING:
                if _is_stale(existing):
                    existing.delete()
                else:
                    return in_flight
            else:
                return self._replay(existing)

        response = self.get_response(request)
        if self._no_store(request, response):
            if record is not None:
                record.delete()
            if response.has_header("X-Idempotency-Store"):
                del response["X-Idempotency-Store"]
            return response

        if 200 <= response.status_code < 300:
            content = getattr(response, "content", b"")
            if content:
                try:
                    body = json.loads(content.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    body = {"raw": content.decode("utf-8", errors="replace")}
            else:
                body = {"empty": True}
            IdempotencyRecord.objects.filter(pk=record.pk).update(
                response_status=response.status_code,
                response_body=body,
            )
        elif record is not None:
            record.delete()
        return response

    @staticmethod
    def _replay(record) -> HttpResponse:
        body = record.response_body
        if isinstance(body, dict) and body.get("empty"):
            resp = HttpResponse(status=record.response_status)
        elif isinstance(body, dict) and set(body.keys()) == {"raw"}:
            resp = HttpResponse(body["raw"], status=record.response_status)
        else:
            resp = JsonResponse(body, status=record.response_status, safe=not isinstance(body, list))
        resp["Idempotent-Replay"] = "true"
        return resp
