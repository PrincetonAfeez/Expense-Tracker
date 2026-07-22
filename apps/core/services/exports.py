"""Data export job services."""

from __future__ import annotations

import csv
import io
import zipfile

from django.core.files.base import ContentFile
from django.utils import timezone

from apps.core.models import AuditLog, Context, ExportJob, Expense, OutboxEvent, Receipt
from apps.core.services.pdf import render_lines


class ExportError(ValueError):
    pass


def request_export(user, export_type: str, context: Context | None = None, filters: dict | None = None) -> ExportJob:
    if context is not None and not Context.objects.visible_to(user).filter(pk=context.pk).exists():
        raise PermissionError("Not authorized to export this context.")
    filters = filters or {}
    allowed = {"date_from", "date_to", "status", "category_id"}
    unknown = set(filters) - allowed
    if unknown:
        raise ExportError(f"Unsupported export filters: {sorted(unknown)}")
    job = ExportJob.objects.create(
        requested_by=user,
        context=context,
        export_type=export_type,
        filters=filters or {},
        status=ExportJob.Status.QUEUED,
    )
    OutboxEvent.objects.create(
        topic="export.requested",
        payload={"export_id": job.id},
        idempotency_key=f"export.requested:{job.id}",
    )
    return job


def _visible_expenses(job: ExportJob):
    qs = Expense.objects.filter(context__in=Context.objects.visible_to(job.requested_by))
    if job.context_id:
        qs = qs.filter(context_id=job.context_id)
    filters = job.filters or {}
    if filters.get("date_from"):
        qs = qs.filter(date__gte=filters["date_from"])
    if filters.get("date_to"):
        qs = qs.filter(date__lte=filters["date_to"])
    if filters.get("status"):
        qs = qs.filter(status=filters["status"])
    if filters.get("category_id"):
        qs = qs.filter(category_id=filters["category_id"])
    return qs.select_related("context", "payer", "category").order_by("date", "id")


# Each generator returns (payload_bytes, count, content_type, extension, text_preview_or_None).


def _csv_expenses(job: ExportJob):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "id",
            "date",
            "context",
            "payer",
            "description",
            "category",
            "original_amount",
            "original_currency",
            "converted_amount",
            "base_currency",
            "status",
        ]
    )
    count = 0
    for e in _visible_expenses(job):
        writer.writerow(
            [
                e.id,
                e.date,
                e.context.name,
                e.payer_id,
                e.description,
                e.category.name if e.category else "",
                e.original_amount,
                e.original_currency,
                e.converted_amount,
                e.context_base_currency,
                e.status,
            ]
        )
        count += 1
    text = buffer.getvalue()
    return text.encode("utf-8"), count, "text/csv", "csv", text


def _csv_audit(job: ExportJob):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "created_at", "actor", "action", "object_type", "object_id"])
    count = 0
    audits = AuditLog.objects.filter(context__in=Context.objects.visible_to(job.requested_by))
    if job.context_id:
        audits = audits.filter(context_id=job.context_id)
    for a in audits.order_by("id"):
        writer.writerow([a.id, a.created_at.isoformat(), a.actor_id, a.action, a.object_type, a.object_id])
        count += 1
    text = buffer.getvalue()
    return text.encode("utf-8"), count, "text/csv", "csv", text


def _pdf_expenses(job: ExportJob):
    lines, count = [], 0
    for e in _visible_expenses(job):
        lines.append(f"{e.date}  {e.description[:40]:40}  {e.converted_amount} {e.context_base_currency}  [{e.status}]")
        count += 1
    title = f"Expense report - {job.context.name if job.context else 'all contexts'}"
    return render_lines(title, lines), count, "application/pdf", "pdf", None


def _receipt_bundle(job: ExportJob):
    receipts = Receipt.objects.filter(context__in=Context.objects.visible_to(job.requested_by), deleted_at__isnull=True)
    if job.context_id:
        receipts = receipts.filter(context_id=job.context_id)
    buffer = io.BytesIO()
    count = 0
    seen: dict[str, int] = {}
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for r in receipts.order_by("id"):
            try:
                with r.file.open("rb") as fh:  # context manager guarantees close
                    data = fh.read()
            except (FileNotFoundError, ValueError):
                continue
            name = r.original_filename or f"receipt_{r.id}"
            if name in seen:
                seen[name] += 1
                stem, _, ext = name.rpartition(".")
                name = f"{stem}_{seen[name]}.{ext}" if ext else f"{name}_{seen[name]}"
            else:
                seen[name] = 0
            zf.writestr(f"receipts/{name}", data)
            count += 1
    return buffer.getvalue(), count, "application/zip", "zip", None


def _user_data(job: ExportJob):
    from django.db.models import Q

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "date", "context", "description", "original_amount", "original_currency", "status", "role"])
    count = 0
    qs = Expense.objects.filter(Q(payer=job.requested_by) | Q(created_by=job.requested_by)).select_related("context")
    for e in qs.order_by("id"):
        role = "payer" if e.payer_id == job.requested_by_id else "creator"
        writer.writerow(
            [e.id, e.date, e.context.name, e.description, e.original_amount, e.original_currency, e.status, role]
        )
        count += 1
    text = buffer.getvalue()
    return text.encode("utf-8"), count, "text/csv", "csv", text


_GENERATORS = {
    ExportJob.Type.CSV_EXPENSES: _csv_expenses,
    ExportJob.Type.AUDIT: _csv_audit,
    ExportJob.Type.PDF_EXPENSES: _pdf_expenses,
    ExportJob.Type.RECEIPT_BUNDLE: _receipt_bundle,
    ExportJob.Type.USER_DATA: _user_data,
}


def generate_export(job: ExportJob) -> ExportJob:
    """Render the export (access-scoped to the requester) through Django storage
    and mark it ready. Idempotent: a job already READY is returned unchanged."""
    if job.status == ExportJob.Status.READY:
        return job
    job.status = ExportJob.Status.PROCESSING
    job.save(update_fields=["status", "updated_at"])
    generator = _GENERATORS.get(job.export_type)
    if generator is None:
        job.status = ExportJob.Status.FAILED
        job.save(update_fields=["status", "updated_at"])
        raise ExportError(f"Unknown export type: {job.export_type}")
    payload, count, content_type, ext, text = generator(job)
    job.row_count = count
    job.content_type = content_type
    # The file (via storage) is the canonical artifact; keep only a bounded
    # inline preview for text exports rather than duplicating the whole payload.
    job.content = text[:4000] if text else ""
    job.file_name = f"{job.export_type}_{job.id}.{ext}"
    job.file.save(job.file_name, ContentFile(payload), save=False)
    job.status = ExportJob.Status.READY
    job.completed_at = timezone.now()
    job.save(
        update_fields=[
            "content",
            "content_type",
            "file",
            "row_count",
            "file_name",
            "status",
            "completed_at",
            "updated_at",
        ]
    )
    OutboxEvent.objects.get_or_create(
        idempotency_key=f"export.ready:{job.id}",
        defaults={"topic": "export.ready", "payload": {"export_id": job.id, "user_id": job.requested_by_id}},
    )
    return job
