"""Custom authentication backends and API token auth."""

from __future__ import annotations

from datetime import timedelta

from django.db import models
from django.utils import timezone
from rest_framework import authentication, exceptions
from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.core.models import APIToken

# Only refresh last_used_at at most this often, to avoid a write on every request.
_LAST_USED_THROTTLE = timedelta(minutes=1)


class APITokenAuthentication(authentication.BaseAuthentication):
    """Authenticates ``Authorization: Api-Key <prefix>.<secret>``.

    Only the SHA-256 hash of the key is stored, so a database leak does not
    expose usable credentials. Revoked tokens never authenticate.
    """

    keyword = b"api-key"

    def authenticate(self, request):
        header = authentication.get_authorization_header(request).split()
        if not header or header[0].lower() != self.keyword:
            return None
        if len(header) != 2:
            raise exceptions.AuthenticationFailed("Invalid API key header.")
        raw_key = header[1].decode("utf-8", errors="ignore")
        now = timezone.now()
        token = (
            APIToken.objects.filter(hashed_key=APIToken.hash_key(raw_key), revoked_at__isnull=True)
            .filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))
            .select_related("user")
            .first()
        )
        if token is None:
            raise exceptions.AuthenticationFailed("Invalid, revoked, or expired API token.")
        if not token.user.is_active:
            raise exceptions.AuthenticationFailed("User inactive or deleted.")
        now = timezone.now()
        if token.last_used_at is None or (now - token.last_used_at) > _LAST_USED_THROTTLE:
            APIToken.objects.filter(pk=token.pk).update(last_used_at=now)
        return (token.user, token)

    def authenticate_header(self, request):
        return "Api-Key"


class HasTokenScope(BasePermission):
    """When the request is authenticated by an API token, require the matching
    scope (``read`` for safe methods, ``write`` otherwise). Session-authenticated
    (browser) requests are unaffected."""

    message = "API token is missing the required scope."

    def has_permission(self, request, view):
        token = getattr(request, "auth", None)
        if not isinstance(token, APIToken):
            return True
        required = "read" if request.method in SAFE_METHODS else "write"
        return token.has_scope(required)
