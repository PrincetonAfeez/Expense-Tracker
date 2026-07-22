"""OpenAPI schema generation helpers."""

from __future__ import annotations

from rest_framework.routers import DefaultRouter
from rest_framework.viewsets import ViewSetMixin


def build_openapi_paths(router: DefaultRouter) -> dict:
    """Build OpenAPI path entries from the DRF router registry."""
    write = {
        "parameters": [{"name": "Idempotency-Key", "in": "header", "required": False, "schema": {"type": "string"}}]
    }
    paths: dict = {}

    for prefix, viewset, _basename in router.registry:
        collection = f"/api/v1/{prefix}/"
        detail = f"/api/v1/{prefix}/{{id}}/"
        paths[collection] = {"get": {"summary": f"List {prefix.replace('-', ' ')}"}}
        if _has_create(viewset):
            paths[collection]["post"] = {"summary": f"Create {prefix.rstrip('s')}", **write}
        paths[detail] = {"get": {"summary": f"Retrieve {prefix.rstrip('s')}"}}
        for action in getattr(viewset, "get_extra_actions", lambda: [])():
            method = next(iter(action.mapping.keys()), "post")
            url = action.url_path or action.url_name
            path = f"/api/v1/{prefix}/{{id}}/{url}/" if action.detail else f"/api/v1/{prefix}/{url}/"
            paths.setdefault(path, {})[method] = {"summary": (action.__doc__ or action.url_name or url).strip(), **write}

    extra = {
        "/api/v1/contexts/{id}/balances/": {"get": {"summary": "Ledger-fold balances for a context"}},
        "/api/v1/contexts/{id}/settlement-suggestions/": {"get": {"summary": "Simplified settlement suggestions"}},
        "/api/v1/contexts/{id}/report/": {"get": {"summary": "Context spend report"}},
        "/api/v1/expenses/{id}/needs-info/": {"post": {"summary": "Request more information", **write}},
        "/api/v1/expenses/{id}/discard/": {"post": {"summary": "Discard a draft expense", **write}},
        "/api/v1/receipts/{id}/download/": {"get": {"summary": "Download receipt (session or signed token)"}},
        "/api/v1/receipts/{id}/signed-url/": {"get": {"summary": "Issue a time-limited signed download URL"}},
        "/api/v1/me/export/": {"post": {"summary": "GDPR data export", **write}},
        "/api/v1/me/delete/": {"post": {"summary": "GDPR account erasure", **write}},
        "/api/v1/inbound-email/": {"post": {"summary": "Inbound receipt email webhook"}},
        "/api/v1/assistant/ask/": {"post": {"summary": "Reporting assistant query", **write}},
        "/api/v1/invitations/accept/": {"post": {"summary": "Accept an invitation", **write}},
        "/api/v1/guest-settle/": {"post": {"summary": "Create a guest settle magic link", **write}},
        "/api/v1/organizations/{id}/consolidated/": {"get": {"summary": "Multi-entity consolidated spend report"}},
        "/api/v1/organizations/{id}/delete/": {"post": {"summary": "Tombstone organization (owner/admin)", **write}},
        "/api/v1/support/expenses/{id}/timeline/": {"get": {"summary": "Support read-only expense timeline"}},
    }
    for path, ops in extra.items():
        paths.setdefault(path, {}).update(ops)
    return dict(sorted(paths.items()))


def _has_create(viewset) -> bool:
    if not issubclass(viewset, ViewSetMixin):
        return False
    return hasattr(viewset, "create") and "post" in getattr(viewset, "http_method_names", ["get", "post"])
