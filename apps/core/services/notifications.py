"""Notification dispatch and templating services."""

from __future__ import annotations

from django.conf import settings
from django.core.mail import send_mail
from django.db import models
from django.utils import timezone

from apps.core.models import NotificationDelivery, NotificationPreference, NotificationTemplate

DEFAULT_TEMPLATES = {
    "expense.submitted": ("Expense submitted", "Expense {expense_id} was submitted for approval."),
    "expense.approved": ("Expense approved", "Expense {expense_id} was approved."),
    "expense.rejected": ("Expense rejected", "Expense {expense_id} was rejected: {reason}"),
    "expense.needs_info": ("More info needed", "Expense {expense_id} needs more information: {reason}"),
    "expense.reimbursed": ("Expense reimbursed", "Expense {expense_id} was reimbursed."),
    "settlement.recorded": ("Settlement recorded", "A settlement of {amount} was recorded."),
    "budget.exceeded": ("Budget exceeded", "Budget for {category} exceeded: {actual}/{budget}."),
    "policy.violation": ("Policy warning", "Policy issue on expense {expense_id}: {message}"),
    "duplicate.detected": ("Possible duplicate", "Expense {expense_id} may duplicate {other_id}."),
    "export.ready": ("Export ready", "Your export {export_id} is ready."),
}


def _render(topic: str, data: dict) -> tuple[str, str]:
    template = NotificationTemplate.objects.filter(topic=topic).first()
    if template:
        subject, body = template.subject, template.body
    else:
        subject, body = DEFAULT_TEMPLATES.get(topic, (topic, "{topic} event"))
    data = {"topic": topic, **data}
    try:
        return subject.format(**data), body.format(**data)
    except (KeyError, IndexError):
        return subject, body


def is_enabled(user, topic: str, channel: str = "email") -> bool:
    pref = NotificationPreference.objects.filter(user=user, topic=topic, channel=channel).first()
    return True if pref is None else pref.enabled


def queue_notification(
    user, topic: str, dedupe_key: str, data: dict | None = None, channel: str = "email"
) -> NotificationDelivery | None:
    """Idempotently queue a notification. dedupe_key makes redelivery safe."""
    # No deliverable recipient -> nothing to queue (avoids phantom "sent" rows).
    if channel == "email" and (user is None or not getattr(user, "email", "")):
        return None
    if user is not None and not is_enabled(user, topic, channel):
        return None
    subject, body = _render(topic, data or {})
    delivery, _ = NotificationDelivery.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults={
            "user": user,
            "topic": topic,
            "channel": channel,
            "subject": subject,
            "body": body,
        },
    )
    return delivery


# Channels a recipient is notified over by default. Email is required; in-app
# is a stored delivery the user reads via the notifications API.
DEFAULT_CHANNELS = ("email", "in_app")


def notify_user(user, topic: str, dedupe_key: str, data: dict | None = None, channels=DEFAULT_CHANNELS) -> list:
    """Fan a notification out to each enabled channel for the recipient."""
    if user is None:
        return []  # no recipient -> nothing to deliver on any channel
    created = []
    for channel in channels:
        delivery = queue_notification(user, topic, f"{dedupe_key}:{channel}", data, channel=channel)
        if delivery is not None:
            created.append(delivery)
    return created


def deliver_pending(limit: int = 200) -> int:
    """Deliver queued notifications and retry transiently-failed ones with
    backoff (up to max_attempts, then dead-letter). Email goes through the
    configured backend; in-app deliveries are marked sent (read via the API).
    Idempotent: already-sent deliveries are skipped."""
    from datetime import timedelta

    now = timezone.now()
    due = NotificationDelivery.objects.filter(
        models.Q(status=NotificationDelivery.Status.QUEUED)
        | models.Q(status=NotificationDelivery.Status.FAILED, next_attempt_at__isnull=False, next_attempt_at__lte=now)
    )
    sent = 0
    for delivery in due[:limit]:
        delivery.attempts += 1
        try:
            if delivery.channel == "email":
                recipient = getattr(delivery.user, "email", "") if delivery.user else ""
                if recipient:
                    send_mail(
                        delivery.subject,
                        delivery.body,
                        getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@example.com"),
                        [recipient],
                        fail_silently=False,
                    )
            delivery.status = NotificationDelivery.Status.SENT
            delivery.sent_at = timezone.now()
            delivery.error = ""
            delivery.next_attempt_at = None
        except Exception as exc:  # pragma: no cover - backend failure path
            delivery.error = str(exc)[:2000]
            delivery.status = NotificationDelivery.Status.FAILED
            if delivery.attempts >= delivery.max_attempts:
                delivery.next_attempt_at = None  # terminal dead-letter
            else:
                delivery.next_attempt_at = timezone.now() + timedelta(minutes=min(2**delivery.attempts, 60))
        delivery.save(update_fields=["status", "attempts", "sent_at", "error", "next_attempt_at", "updated_at"])
        if delivery.status == NotificationDelivery.Status.SENT:
            sent += 1
    return sent
