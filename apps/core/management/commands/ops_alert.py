"""Management command to emit operational alerts."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand
from django.db import connection
from django.utils import timezone

from apps.core.models import OutboxEvent, Payment


class Command(BaseCommand):
    help = (
        "Evaluate operational health (DB reachability, outbox dead-letters, and "
        "outbox backlog age) against thresholds and exit non-zero when unhealthy. "
        "Run on a short cron/monitor so a non-zero exit pages the on-call engineer "
        "(see docs/runbooks/monitoring.md). Emits a single JSON line for log/alert "
        "pipelines."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-dead-letters", type=int, default=0, help="Alert if failed (dead-lettered) outbox events exceed this."
        )
        parser.add_argument(
            "--max-backlog-minutes",
            type=int,
            default=15,
            help="Alert if the oldest due-but-unprocessed outbox event is older than this.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        problems = []

        # 1. Database reachability (readiness).
        db_ok = True
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception as exc:  # pragma: no cover - only on real outage
            db_ok = False
            problems.append(f"database unreachable: {exc}")

        # 2. Dead-letter backlog.
        dead = OutboxEvent.objects.filter(status=OutboxEvent.Status.FAILED).count()
        if dead > options["max_dead_letters"]:
            problems.append(f"dead-lettered outbox events: {dead} > {options['max_dead_letters']}")

        # 3. Oldest pending/due event age (delivery freshness / stuck worker).
        from django.db.models import Q

        oldest = (
            OutboxEvent.objects.filter(status=OutboxEvent.Status.PENDING)
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .order_by("created_at")
            .values_list("created_at", flat=True)
            .first()
        )
        backlog_minutes = 0
        if oldest is not None:
            backlog_minutes = int((now - oldest).total_seconds() // 60)
            if backlog_minutes > options["max_backlog_minutes"]:
                problems.append(f"outbox backlog age {backlog_minutes}m > {options['max_backlog_minutes']}m")

        # 4. Payments that succeeded at the gateway but failed to mark reimbursed.
        stuck_payouts = Payment.objects.filter(status=Payment.Status.NEEDS_RECONCILE).count()
        if stuck_payouts:
            problems.append(f"payments needing reconcile: {stuck_payouts}")

        healthy = not problems
        report = {
            "healthy": healthy,
            "database": "ok" if db_ok else "down",
            "dead_letters": dead,
            "backlog_minutes": backlog_minutes,
            "stuck_payouts": stuck_payouts,
            "problems": problems,
        }
        self.stdout.write(json.dumps(report))
        if not healthy:
            # Non-zero exit is the paging signal for the cron/monitor.
            raise SystemExit(1)
