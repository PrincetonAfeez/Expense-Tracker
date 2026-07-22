"""Management command to process outbox events."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import models, transaction
from django.utils import timezone

from apps.core.models import Expense, ExportJob, Membership, OutboxEvent, Payment, Settlement
from apps.core.services.exports import generate_export
from apps.core.services.notifications import deliver_pending, notify_user
from apps.core.services.pay import reconcile_reimbursement_payment
from apps.core.services.workflows import APPROVER_ROLES

logger = logging.getLogger("apps.core.outbox")

# Which party each workflow topic should notify.
_TO_SUBMITTER = {"expense.approved", "expense.rejected", "expense.needs_info", "expense.reimbursed"}
_TO_APPROVERS = {"expense.submitted"}


def _user(pk):
    if pk is None:
        return None
    return get_user_model().objects.filter(pk=pk).first()


def _approvers(context):
    user_ids = Membership.objects.filter(
        context=context, state=Membership.State.ACTIVE, role__in=APPROVER_ROLES
    ).values_list("user_id", flat=True)
    return list(get_user_model().objects.filter(pk__in=user_ids))


def _handle(event: OutboxEvent) -> None:
    """Dispatch a single outbox event by QUEUEING notifications and running
    exports. Delivery (email I/O) happens after the DB transaction commits, in
    the command loop. Handlers are idempotent on redelivery."""
    topic = event.topic
    payload = event.payload or {}
    base_dedupe = f"outbox:{event.id}"

    if topic in _TO_SUBMITTER:
        expense = Expense.objects.filter(pk=payload.get("expense_id")).select_related("created_by").first()
        if expense:
            notify_user(
                expense.created_by, topic, base_dedupe, {"expense_id": expense.id, "reason": payload.get("reason", "")}
            )
    elif topic in _TO_APPROVERS:
        expense = Expense.objects.filter(pk=payload.get("expense_id")).select_related("context", "created_by").first()
        if expense:
            for approver in _approvers(expense.context):
                if approver.id == expense.created_by_id:
                    continue  # don't notify the submitter about their own submission
                notify_user(approver, topic, f"{base_dedupe}:{approver.id}", {"expense_id": expense.id})
    elif topic == "settlement.recorded":
        settlement = Settlement.objects.filter(pk=payload.get("settlement_id")).select_related("payee").first()
        if settlement:
            notify_user(settlement.payee, topic, base_dedupe, {"amount": str(settlement.converted_amount)})
    elif topic == "export.requested":
        job = ExportJob.objects.filter(pk=payload.get("export_id")).first()
        if job:
            generate_export(job)
    elif topic == "export.ready":
        notify_user(_user(payload.get("user_id")), topic, base_dedupe, {"export_id": payload.get("export_id")})
    elif topic == "budget.exceeded":
        member_ids = Membership.objects.filter(
            context_id=payload.get("context_id"), state=Membership.State.ACTIVE
        ).values_list("user_id", flat=True)
        for user in get_user_model().objects.filter(pk__in=member_ids):
            notify_user(
                user,
                topic,
                f"{base_dedupe}:{user.id}",
                {
                    "category": payload.get("category_id"),
                    "actual": payload.get("actual"),
                    "budget": payload.get("budget"),
                },
            )
    elif topic == "payment.reconcile_reimbursement":
        payment = Payment.objects.filter(pk=payload.get("payment_id")).first()
        actor = _user(payload.get("actor_id"))
        if payment is not None and actor is not None:
            reconcile_reimbursement_payment(payment, actor)
    else:
        logger.info("outbox.noop topic=%s payload=%s", topic, payload)

    # Fan out to external webhook subscribers (platform integrations).
    from apps.core.models import Context
    from apps.core.services.webhooks import fan_out

    ctx = Context.objects.filter(pk=payload.get("context_id")).first() if payload.get("context_id") else None
    fan_out(topic, payload, context=ctx)


class Command(BaseCommand):
    help = "Process pending transactional-outbox events (at-least-once, idempotent handlers)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument(
            "--forever", action="store_true", help="Loop until SIGTERM/SIGINT, draining the current batch first."
        )
        parser.add_argument(
            "--sleep", type=float, default=5.0, help="Seconds to sleep between passes in --forever mode."
        )

    def handle(self, *args, **options):
        if options["forever"]:
            self._run_forever(options)
            return
        self._run_once(options["limit"])

    def _run_forever(self, options):
        """Poll loop with graceful shutdown: a SIGTERM/SIGINT sets a flag and the
        loop exits *after* the in-flight batch commits, so a deploy/scale-down
        never kills a half-processed batch (jobs are idempotent regardless)."""
        import signal
        import time

        self._stop = False

        def _request_stop(signum, frame):
            self._stop = True
            self.stdout.write(self.style.WARNING(f"Received signal {signum}; draining then exiting."))

        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)
        while not self._stop:
            self._run_once(options["limit"])
            # Sleep in short slices so shutdown is responsive.
            slept = 0.0
            while not self._stop and slept < options["sleep"]:
                time.sleep(min(0.5, options["sleep"] - slept))
                slept += 0.5

    def _run_once(self, limit):
        now = timezone.now()
        processed, failed = 0, 0
        due = OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING).filter(
            models.Q(next_attempt_at__isnull=True) | models.Q(next_attempt_at__lte=now)
        )
        for event in due.order_by("id")[:limit]:
            with transaction.atomic():
                locked = OutboxEvent.objects.select_for_update().get(pk=event.pk)
                if locked.status != OutboxEvent.Status.PENDING:  # another worker won the race
                    continue
                locked.attempts += 1
                try:
                    _handle(locked)
                except Exception as exc:  # pragma: no cover - defensive
                    locked.last_error = str(exc)[:2000]
                    if locked.attempts >= locked.max_attempts:
                        locked.status = OutboxEvent.Status.FAILED  # dead-letter
                        failed += 1
                        logger.error("outbox.dead_letter topic=%s attempts=%s", locked.topic, locked.attempts)
                    else:
                        # Exponential backoff: 2**attempts minutes, capped at 1h.
                        delay = min(2**locked.attempts, 60)
                        locked.next_attempt_at = timezone.now() + timedelta(minutes=delay)
                        logger.warning(
                            "outbox.retry topic=%s attempts=%s in=%smin", locked.topic, locked.attempts, delay
                        )
                    locked.save(update_fields=["attempts", "status", "next_attempt_at", "last_error", "updated_at"])
                    continue
                locked.status = OutboxEvent.Status.PROCESSED
                locked.processed_at = timezone.now()
                locked.last_error = ""
                locked.save(update_fields=["attempts", "status", "processed_at", "last_error", "updated_at"])
                processed += 1
        # Deliver queued notifications and webhooks once, after commits — never
        # inside a DB transaction holding row locks (spec §12.2: send after commit).
        from apps.core.services.webhooks import deliver_pending_webhooks

        delivered = deliver_pending()
        hooks = deliver_pending_webhooks()
        self.stdout.write(
            self.style.SUCCESS(
                f"Processed {processed}, dead-lettered {failed}; delivered {delivered}; webhooks {hooks}."
            )
        )
