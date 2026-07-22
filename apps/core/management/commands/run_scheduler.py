"""Management command to run scheduled background jobs."""

from __future__ import annotations

from django.core.management import call_command
from django.core.management.base import BaseCommand

from apps.core.models import BankConnection
from apps.core.services.finops import detect_subscriptions
from apps.core.services.pay import reconcile_pending_payouts


class Command(BaseCommand):
    help = "Run one pass of scheduled jobs (outbox/webhooks, SaaS-spend detection). Invoke on a cron/worker loop."

    def handle(self, *args, **options):
        # Transactional side effects (notifications, webhooks, exports).
        call_command("process_outbox")
        reconciled = reconcile_pending_payouts()
        # SaaS-spend detection across bank-connected contexts.
        detected = 0
        for conn in BankConnection.objects.filter(is_active=True).select_related("context"):
            detected += detect_subscriptions(conn.context)
        self.stdout.write(
            self.style.SUCCESS(
                f"Scheduler pass complete; reconciled {reconciled} payouts; "
                f"subscriptions detected/updated: {detected}."
            )
        )
