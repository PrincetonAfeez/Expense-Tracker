"""Management command to prune old operational data."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import IdempotencyRecord, NotificationDelivery, OutboxEvent, Receipt


class Command(BaseCommand):
    help = (
        "Prune operational tables that grow unbounded. Never touches AuditLog or "
        "LedgerEntry (append-only records of record)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--idempotency-hours", type=int, default=72)
        parser.add_argument("--processed-days", type=int, default=30)
        parser.add_argument(
            "--audit-retention-days",
            type=int,
            default=2555,
            help="Drop audit log rows older than this (default ~7 years). Ledger is never pruned.",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        idem_cutoff = now - timedelta(hours=options["idempotency_hours"])
        processed_cutoff = now - timedelta(days=options["processed_days"])
        audit_cutoff = now - timedelta(days=options["audit_retention_days"])

        idem, _ = IdempotencyRecord.objects.filter(created_at__lt=idem_cutoff).delete()
        outbox, _ = OutboxEvent.objects.filter(
            status=OutboxEvent.Status.PROCESSED, processed_at__lt=processed_cutoff
        ).delete()
        notes, _ = NotificationDelivery.objects.filter(
            status=NotificationDelivery.Status.SENT, sent_at__lt=processed_cutoff
        ).delete()
        from apps.core.models import AuditLog

        audit_eligible = AuditLog.objects.filter(created_at__lt=audit_cutoff).count()

        # Purge soft-deleted receipts (GDPR erasure / discarded drafts): remove
        # the storage blob then the row once past the retention window.
        receipts = 0
        for receipt in Receipt.objects.filter(deleted_at__isnull=False, deleted_at__lt=processed_cutoff):
            if receipt.file:
                try:
                    receipt.file.delete(save=False)
                except Exception:  # pragma: no cover - storage best-effort
                    pass
            receipt.delete()
            receipts += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Pruned idempotency={idem} outbox={outbox} notifications={notes} receipts={receipts} "
                f"audit_eligible_for_archive={audit_eligible} (audit log rows are never deleted; "
                f"export via dump_db and ship off-host per docs/runbooks/backup-restore.md)."
            )
        )
