"""Marketplace app listing and install services."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from apps.core.models import APIToken, AppInstallation, MarketplaceApp, Organization


@transaction.atomic
def install_app(app: MarketplaceApp, organization: Organization, user) -> AppInstallation:
    """Install a marketplace app for an organization, minting a scoped API token
    the app authenticates with. The raw key is returned once on the token."""
    existing = AppInstallation.objects.select_for_update().filter(app=app, organization=organization).first()
    # Re-install rotates the credential: revoke the prior token so old keys can't
    # keep authenticating after a re-install/key-rotation.
    if existing and existing.api_token_id and existing.api_token.revoked_at is None:
        APIToken.objects.filter(pk=existing.api_token_id).update(revoked_at=timezone.now())
    scopes = ",".join(app.scopes) if app.scopes else "read"
    token, raw_key = APIToken.issue(user, f"marketplace:{app.slug}", scopes=scopes)
    installation, _ = AppInstallation.objects.update_or_create(
        app=app, organization=organization, defaults={"installed_by": user, "api_token": token}
    )
    installation._raw_key = raw_key  # transient, surfaced once by the caller
    return installation
