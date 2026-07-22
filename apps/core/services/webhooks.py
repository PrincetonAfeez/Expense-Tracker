"""Outbound webhook delivery services."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timedelta

from django.utils import timezone
from django.utils.module_loading import import_string

from apps.core.models import Context, WebhookDelivery, WebhookEndpoint


class WebhookSender:
    """Delivers a signed payload to a subscriber URL. The simulator records the
    delivery instead of making a network call (dev/CI); the http sender POSTs."""

    name = "base"

    def send(self, url: str, body: bytes, signature: str) -> int:  # pragma: no cover - abstract
        raise NotImplementedError


class SimulatedWebhookSender(WebhookSender):
    name = "simulated"

    def send(self, url: str, body: bytes, signature: str) -> int:
        if "fail" in url:  # let tests exercise the failure/retry path
            raise RuntimeError("simulated delivery failure")
        return 200


class HttpWebhookSender(WebhookSender):
    """POST signed payloads to subscriber URLs with a hard timeout."""

    name = "http"

    def send(self, url: str, body: bytes, signature: str) -> int:
        from apps.core.services.integration_http import IntegrationHTTPError, http_json_request

        status, _payload = http_json_request(
            url,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Webhook-Signature": signature,
            },
            body=body,
        )
        if status >= 400:
            raise IntegrationHTTPError(f"Webhook delivery failed with HTTP {status}")
        return status


def get_sender() -> WebhookSender:
    from django.conf import settings

    dotted = getattr(settings, "WEBHOOK_SENDER", "apps.core.services.webhooks.SimulatedWebhookSender")
    return import_string(dotted)()


def fan_out(topic: str, payload: dict, context: Context | None = None) -> int:
    """Create WebhookDelivery rows for every active endpoint subscribed to the
    topic. Called from the outbox processor."""
    endpoints = WebhookEndpoint.objects.filter(is_active=True)
    if context is not None:
        endpoints = endpoints.filter(models_q(context))
    created = 0
    for ep in endpoints:
        if ep.topics and topic not in ep.topics:
            continue
        WebhookDelivery.objects.get_or_create(
            endpoint=ep,
            event_topic=topic,
            payload=payload,
            defaults={},
        )
        created += 1
    return created


def models_q(context):
    from django.db.models import Q

    return Q(context=context) | Q(context__isnull=True)


def _sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def deliver_pending_webhooks(limit: int = 200) -> int:
    """Deliver pending/retryable webhook deliveries with HMAC signing, backoff,
    and dead-lettering. Returns the number delivered."""
    sender = get_sender()
    now = timezone.now()
    from django.db.models import Q

    due = WebhookDelivery.objects.filter(
        Q(status=WebhookDelivery.Status.PENDING)
        | Q(status=WebhookDelivery.Status.FAILED, next_attempt_at__isnull=False, next_attempt_at__lte=now)
    ).select_related("endpoint")
    delivered = 0
    for d in due[:limit]:
        d.attempts += 1
        body = json.dumps({"topic": d.event_topic, "data": d.payload}, sort_keys=True).encode()
        signature = _sign(d.endpoint.secret, body)
        try:
            d.response_status = sender.send(d.endpoint.url, body, signature)
            d.status = WebhookDelivery.Status.DELIVERED
            d.last_error = ""
            d.next_attempt_at = None
            delivered += 1
        except Exception as exc:  # pragma: no cover - sender failure path
            d.last_error = str(exc)[:1000]
            d.status = WebhookDelivery.Status.FAILED
            if d.attempts >= d.max_attempts:
                d.next_attempt_at = None  # dead-letter
            else:
                d.next_attempt_at = now + timedelta(minutes=min(2**d.attempts, 60))
        d.save(update_fields=["attempts", "status", "response_status", "last_error", "next_attempt_at", "updated_at"])
    return delivered
