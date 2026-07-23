"""Pytest fixtures and shared test configuration."""
 
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "expense_platform.settings")
os.environ.setdefault("USE_SQLITE_FOR_TESTS", "1")
# Marks a test run regardless of the DB backend (so the non-manifest static
# storage override applies on both the SQLite and PostgreSQL suites).
os.environ.setdefault("DJANGO_TESTING", "1")

import django

django.setup()

import pytest


@pytest.fixture(autouse=True)
def _entitle_simulated_payouts(monkeypatch):
    """Personal/group contexts sit on the free plan; allow simulated settle-up in tests."""
    from apps.core.models import Context
    from apps.core.services import billing

    real_require = billing.require_feature

    def _require(context, feature):
        if feature == "payouts" and context.type in (Context.Type.GROUP, Context.Type.PERSONAL):
            return None
        return real_require(context, feature)

    monkeypatch.setattr(billing, "require_feature", _require)

