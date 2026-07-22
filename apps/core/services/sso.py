"""Single sign-on integration services."""

from __future__ import annotations

import jwt
from jwt import PyJWKClient

from django.db import transaction

from apps.core.models import SSOConnection
from apps.core.services.integration_http import IntegrationTimeout, http_json_request


class SSOError(ValueError):
    pass


def connection_for_email(email: str) -> SSOConnection | None:
    domain = email.split("@")[-1].lower() if "@" in email else ""
    return SSOConnection.objects.filter(email_domain__iexact=domain, is_active=True).first()


def _validate_simulated(email: str, assertion: dict | None) -> None:
    from django.conf import settings

    if not settings.DEBUG and not getattr(settings, "TESTING", False):
        raise SSOError("Simulated SSO is disabled outside development and test environments.")
    if not assertion or assertion.get("email", "").lower() != email:
        raise SSOError("SSO assertion did not verify.")


def _validate_oidc(connection: SSOConnection, id_token: str, email: str) -> None:
    config = connection.config or {}
    issuer = (config.get("issuer") or "").rstrip("/")
    client_id = config.get("client_id") or ""
    if not issuer or not client_id:
        raise SSOError("OIDC connection is missing issuer or client_id in config.")
    discovery_url = config.get("discovery_url") or f"{issuer}/.well-known/openid-configuration"
    try:
        status, meta = http_json_request(discovery_url)
    except IntegrationTimeout as exc:
        raise SSOError("OIDC discovery timed out.") from exc
    if status >= 400 or not meta.get("jwks_uri"):
        raise SSOError("OIDC discovery failed.")
    try:
        jwks_client = PyJWKClient(meta["jwks_uri"])
        signing_key = jwks_client.get_signing_key_from_jwt(id_token)
        claims = jwt.decode(
            id_token,
            signing_key.key,
            algorithms=["RS256", "ES256"],
            audience=client_id,
            issuer=issuer,
            options={"require": ["exp", "iss", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise SSOError("OIDC token validation failed.") from exc
    token_email = (claims.get("email") or claims.get("preferred_username") or "").lower()
    if not token_email:
        raise SSOError("OIDC token did not include an email claim.")
    if token_email != email:
        raise SSOError("OIDC token email does not match the submitted address.")


def _validate_saml(connection: SSOConnection, assertion: dict | None, email: str) -> None:
    if not assertion or not assertion.get("verified"):
        raise SSOError("SAML assertion did not verify.")
    if assertion.get("email", "").lower() != email:
        raise SSOError("SAML assertion email mismatch.")


def validate_sso_assertion(connection: SSOConnection, email: str, assertion: dict | None) -> None:
    email = email.strip().lower()
    if connection.provider == "simulated" and assertion is None:
        from django.conf import settings

        if settings.DEBUG or getattr(settings, "TESTING", False):
            assertion = {"email": email, "verified": True}
    if connection.provider == "simulated":
        _validate_simulated(email, assertion)
    elif connection.provider == "oidc":
        token = (assertion or {}).get("id_token") if assertion else None
        if not token:
            raise SSOError("OIDC login requires an id_token.")
        _validate_oidc(connection, token, email)
    elif connection.provider == "saml":
        _validate_saml(connection, assertion, email)
    else:
        raise SSOError(f"Unsupported SSO provider: {connection.provider}")


@transaction.atomic
def sso_authenticate(email: str, assertion: dict | None = None):
    """Authenticate via SSO and JIT-provision the user when needed."""
    from django.contrib.auth import get_user_model

    from apps.core.models import AuditLog

    email = email.strip().lower()
    connection = connection_for_email(email)
    if connection is None:
        raise SSOError("No active SSO connection for this email domain.")
    validate_sso_assertion(connection, email, assertion)

    User = get_user_model()
    user, created = User.objects.get_or_create(username=email, defaults={"email": email})
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    AuditLog.objects.create(
        actor=user,
        action="user.sso_login",
        object_type="User",
        object_id=str(user.id),
        metadata={"provider": connection.provider, "jit_provisioned": created},
    )
    return user, connection
