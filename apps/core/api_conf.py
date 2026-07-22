"""API configuration helpers and shared request wiring."""

from __future__ import annotations

from rest_framework.pagination import CursorPagination
from rest_framework.views import exception_handler as drf_exception_handler

from apps.core.services.policies import PolicyBlocked
from apps.core.services.workflows import TransitionError


class TimestampedCursorPagination(CursorPagination):
    """Cursor pagination ordered by the model's real timestamp column.

    DRF's default ``ordering = '-created'`` references a column these models do
    not have, which raises FieldError on every list endpoint.
    """

    ordering = "-created_at"
    page_size = 50


def _request_id(context) -> str:
    request = context.get("request") if context else None
    if request is None:
        return ""
    return request.META.get("HTTP_X_REQUEST_ID", "") or getattr(request, "request_id", "")


def exception_handler(exc, context):
    """Translate domain exceptions into the stable error envelope and let DRF
    handle everything else, re-wrapping its response into the same shape."""
    if isinstance(exc, PolicyBlocked):
        return _envelope("policy_blocked", str(exc), status_code=409, context=context)
    if isinstance(exc, TransitionError):
        return _envelope("conflict", str(exc), status_code=409, context=context)
    from apps.core.services.pay import PaymentFailed

    if isinstance(exc, PaymentFailed):
        return _envelope("payment_failed", str(exc), status_code=409, context=context)
    from apps.core.services.billing import FeatureRequired

    if isinstance(exc, FeatureRequired):
        return _envelope(
            "upgrade_required",
            str(exc),
            status_code=403,
            context=context,
            extra={"feature": exc.feature, "upgrade_to": exc.min_plan},
        )
    if isinstance(exc, PermissionError):
        return _envelope("forbidden", str(exc), status_code=403, context=context)
    from django.core.exceptions import ObjectDoesNotExist

    if isinstance(exc, (LookupError, ObjectDoesNotExist)):
        return _envelope("not_found", str(exc) or "Not found.", status_code=404, context=context)
    if isinstance(exc, ValueError):
        return _envelope("invalid_request", str(exc), status_code=400, context=context)

    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    detail = response.data
    fields = {}
    message = "Request failed."
    if isinstance(detail, dict) and "detail" in detail and len(detail) == 1:
        message = str(detail["detail"])
    elif isinstance(detail, dict):
        fields = detail
        message = "Validation failed."
    else:
        message = str(detail)
    code = _code_for_status(response.status_code)
    response.data = {
        "code": code,
        "message": message,
        "fields": fields,
        "request_id": _request_id(context),
    }
    return response


def _envelope(code, message, status_code, context, extra=None):
    from rest_framework.response import Response

    body = {"code": code, "message": message, "fields": {}, "request_id": _request_id(context)}
    if extra:
        body.update(extra)
    return Response(body, status=status_code)


def _code_for_status(status_code: int) -> str:
    return {
        400: "invalid_request",
        401: "unauthenticated",
        403: "forbidden",
        404: "not_found",
        405: "method_not_allowed",
        409: "conflict",
        429: "throttled",
    }.get(status_code, "error")
