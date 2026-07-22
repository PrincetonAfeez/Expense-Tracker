"""Additional API endpoints beyond the core surface."""

from __future__ import annotations

from django.http import FileResponse, HttpResponse
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.authentication import HasTokenScope

from apps.core.models import (
    ApproverDelegation,
    Budget,
    Category,
    Context,
    CostCenter,
    DuplicateExpenseCandidate,
    ExportJob,
    Membership,
    Merchant,
    NotificationDelivery,
    NotificationPreference,
    Project,
    Receipt,
    ReceiptCapture,
    ReimbursementBatch,
    Tag,
)
from apps.core.services.exports import request_export
from apps.core.services.budgets import normalize_budget_month
from apps.core.services.receipts import accept_capture, correct_capture, run_ocr, upload_receipt
from apps.core.services.workflows import create_reimbursement_batch, mark_batch_paid


def _visible_contexts(user):
    return Context.objects.visible_to(user)


ADMIN_ROLES = {Membership.Role.OWNER, Membership.Role.ADMIN, Membership.Role.FINANCE}


def _require_admin(user, context) -> None:
    """Mutations to shared config (taxonomy, budgets) require an owner/admin/
    finance role in the context — reads stay open to all members."""
    if context is None:
        raise PermissionError("A context is required.")
    membership = Membership.objects.filter(context=context, user=user, state=Membership.State.ACTIVE).first()
    if membership is None or membership.role not in ADMIN_ROLES:
        raise PermissionError("Only owner/admin/finance roles may modify this resource.")


class _ScopedByContext(viewsets.ModelViewSet):
    """ModelViewSet that restricts rows to the caller's visible contexts and
    gates writes behind an admin/owner/finance role in the target context."""

    permission_classes = [IsAuthenticated, HasTokenScope]
    context_field = "context"

    def get_queryset(self):
        return self.model.objects.filter(**{f"{self.context_field}__in": _visible_contexts(self.request.user)})

    def perform_create(self, serializer):
        context = serializer.validated_data.get("context")
        if context is not None and not _visible_contexts(self.request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        _require_admin(self.request.user, context)
        serializer.save()

    def perform_update(self, serializer):
        _require_admin(self.request.user, getattr(serializer.instance, self.context_field, None))
        serializer.save()

    def perform_destroy(self, instance):
        _require_admin(self.request.user, getattr(instance, self.context_field, None))
        instance.delete()


# ------------------------------------------------------------------ taxonomy


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "context", "name", "kind"]


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ["id", "context", "name"]


class ProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = ["id", "context", "code", "name", "client_name", "active"]


class CostCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = CostCenter
        fields = ["id", "context", "code", "name"]


class MerchantSerializer(serializers.ModelSerializer):
    class Meta:
        model = Merchant
        fields = ["id", "context", "raw_name", "normalized_name", "domain"]


class CategoryViewSet(_ScopedByContext):
    model = Category
    serializer_class = CategorySerializer


class TagViewSet(_ScopedByContext):
    model = Tag
    serializer_class = TagSerializer


class ProjectViewSet(_ScopedByContext):
    model = Project
    serializer_class = ProjectSerializer


class CostCenterViewSet(_ScopedByContext):
    model = CostCenter
    serializer_class = CostCenterSerializer


class MerchantViewSet(_ScopedByContext):
    model = Merchant
    serializer_class = MerchantSerializer


# ------------------------------------------------------------------ budgets


class BudgetSerializer(serializers.ModelSerializer):
    class Meta:
        model = Budget
        fields = ["id", "context", "category", "month", "amount", "currency"]


class BudgetViewSet(_ScopedByContext):
    model = Budget
    serializer_class = BudgetSerializer

    def perform_create(self, serializer):
        data = serializer.validated_data
        context = data.get("context")
        if context is None or not _visible_contexts(self.request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        category = data["category"]
        if category.context_id != context.id:
            raise PermissionError("Category does not belong to this context.")
        month = normalize_budget_month(data["month"])
        budget, _ = Budget.objects.update_or_create(
            context=context,
            category=category,
            month=month,
            defaults={"amount": data["amount"], "currency": data.get("currency", "USD")},
        )
        serializer.instance = budget


# ------------------------------------------------------------------ receipts


class ReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = Receipt
        fields = ["id", "context", "original_filename", "content_type", "size_bytes", "checksum", "created_at"]


class ReceiptCaptureSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReceiptCapture
        fields = [
            "id",
            "receipt",
            "expense",
            "provider",
            "extracted_merchant",
            "extracted_date",
            "extracted_amount",
            "extracted_currency",
            "confidence",
            "review_status",
        ]


class ReceiptViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = ReceiptSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Receipt.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        context = Context.objects.filter(pk=request.data.get("context")).first()
        if context is None or not _visible_contexts(request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        upload = request.FILES.get("file")
        if upload is None:
            raise serializers.ValidationError({"file": "A file upload is required."})
        receipt = upload_receipt(
            context,
            request.user,
            upload.name,
            upload.content_type or "application/octet-stream",
            upload.read(),
            source="api",
        )
        return Response(ReceiptSerializer(receipt).data, status=201)

    @action(detail=True, methods=["post"])
    def ocr(self, request, pk=None):
        capture = run_ocr(self.get_object(), text_hint=request.data.get("text_hint", ""))
        return Response(ReceiptCaptureSerializer(capture).data, status=201)

    @action(detail=True, methods=["get"], url_path="signed-url")
    def signed_url(self, request, pk=None):
        from django.http import Http404

        receipt = self.get_object()
        if receipt.deleted_at is not None or not receipt.file:
            raise Http404("Receipt not available.")
        from apps.core.services.signed_media import issue_download_token

        token = issue_download_token("receipt", receipt.id, request.user.id)
        return Response(
            {
                "url": request.build_absolute_uri(f"/api/v1/receipts/{receipt.id}/download/?token={token}"),
                "expires_in_seconds": 300,
            }
        )

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        """Access-controlled receipt retrieval. get_object() already scopes to
        the caller's visible contexts; the access is audited."""
        from django.http import Http404

        from apps.core.models import AuditLog
        from apps.core.services.signed_media import verify_download_token

        receipt = self.get_object()
        if receipt.deleted_at is not None or not receipt.file:
            raise Http404("Receipt not available.")
        token = request.query_params.get("token")
        if token:
            verify_download_token(token, "receipt", receipt.id, request.user.id)
        AuditLog.objects.create(
            actor=request.user,
            context=receipt.context,
            action="receipt.accessed",
            object_type="Receipt",
            object_id=str(receipt.id),
        )
        receipt.file.open("rb")
        response = FileResponse(receipt.file, content_type=receipt.content_type or "application/octet-stream")
        response["Content-Disposition"] = f'attachment; filename="{receipt.original_filename}"'
        return response


class ReceiptCaptureViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = ReceiptCaptureSerializer

    def get_queryset(self):
        return ReceiptCapture.objects.filter(receipt__context__in=_visible_contexts(self.request.user))

    @action(detail=True, methods=["post"])
    def accept(self, request, pk=None):
        capture = accept_capture(self.get_object(), request.user)
        return Response(ReceiptCaptureSerializer(capture).data)

    @action(detail=True, methods=["post"])
    def correct(self, request, pk=None):
        fields = {
            k: request.data[k]
            for k in ("extracted_merchant", "extracted_amount", "extracted_currency")
            if k in request.data
        }
        capture = correct_capture(self.get_object(), request.user, **fields)
        return Response(ReceiptCaptureSerializer(capture).data)


# --------------------------------------------------------------- duplicates


class DuplicateCandidateSerializer(serializers.ModelSerializer):
    class Meta:
        model = DuplicateExpenseCandidate
        fields = ["id", "expense", "possible_duplicate", "confidence", "reason_codes", "status"]


class DuplicateCandidateViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = DuplicateCandidateSerializer

    def get_queryset(self):
        return DuplicateExpenseCandidate.objects.filter(expense__context__in=_visible_contexts(self.request.user))

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        from rest_framework.exceptions import ValidationError

        candidate = self.get_object()
        _require_admin(request.user, candidate.expense.context)
        status_value = request.data.get("status", DuplicateExpenseCandidate.Status.DISMISSED)
        valid_statuses = {c.value for c in DuplicateExpenseCandidate.Status}
        if status_value not in valid_statuses:
            raise ValidationError({"status": f"Must be one of: {', '.join(sorted(valid_statuses))}."})
        candidate.status = status_value
        candidate.resolved_by = request.user
        candidate.save(update_fields=["status", "resolved_by", "updated_at"])
        return Response(DuplicateCandidateSerializer(candidate).data)


# ---------------------------------------------------- reimbursement batches


class ReimbursementBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReimbursementBatch
        fields = ["id", "context", "status", "currency", "total_amount", "created_at"]


class ReimbursementBatchViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = ReimbursementBatchSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return ReimbursementBatch.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        context = Context.objects.filter(pk=request.data.get("context")).first()
        if context is None or not _visible_contexts(request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        batch = create_reimbursement_batch(
            context, request.user, request.data.get("expense_ids", []), currency=request.data.get("currency", "USD")
        )
        return Response(ReimbursementBatchSerializer(batch).data, status=201)

    @action(detail=True, methods=["post"], url_path="mark-paid")
    def mark_paid(self, request, pk=None):
        batch = mark_batch_paid(self.get_object(), request.user)
        return Response(ReimbursementBatchSerializer(batch).data)


# -------------------------------------------------------------- notifications


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationDelivery
        fields = ["id", "topic", "channel", "subject", "status", "sent_at", "created_at"]


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = NotificationSerializer

    def get_queryset(self):
        return NotificationDelivery.objects.filter(user=self.request.user).order_by("-id")


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    class Meta:
        model = NotificationPreference
        fields = ["id", "topic", "channel", "enabled", "created_at"]
        read_only_fields = ["created_at"]


class NotificationPreferenceViewSet(viewsets.ModelViewSet):
    """User notification opt-in/out per topic and channel."""

    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = NotificationPreferenceSerializer
    http_method_names = ["get", "post", "put", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return NotificationPreference.objects.filter(user=self.request.user).order_by("topic", "channel")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        obj, _ = NotificationPreference.objects.update_or_create(
            user=request.user,
            topic=serializer.validated_data["topic"],
            channel=serializer.validated_data.get("channel", "email"),
            defaults={"enabled": serializer.validated_data.get("enabled", True)},
        )
        return Response(self.get_serializer(obj).data, status=201)


# ------------------------------------------------------------------ exports


class ExportJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExportJob
        fields = ["id", "export_type", "context", "status", "file_name", "row_count", "created_at", "completed_at"]


class ExportJobViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = ExportJobSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return ExportJob.objects.filter(requested_by=self.request.user)

    def create(self, request, *args, **kwargs):
        context = None
        if request.data.get("context"):
            context = Context.objects.filter(pk=request.data["context"]).first()
        job = request_export(
            request.user,
            request.data.get("export_type", ExportJob.Type.CSV_EXPENSES),
            context=context,
            filters=request.data.get("filters", {}),
        )
        return Response(ExportJobSerializer(job).data, status=201)

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        job = self.get_object()
        if job.status != ExportJob.Status.READY:
            # Generation is async (the outbox worker runs it); don't block the
            # request thread on a potentially large export.
            return Response(
                {
                    "code": "not_ready",
                    "message": f"Export is {job.status}; retry shortly.",
                    "fields": {},
                    "request_id": getattr(request, "request_id", ""),
                },
                status=409,
            )
        if job.file:
            job.file.open("rb")
            response = FileResponse(job.file, content_type=job.content_type or "application/octet-stream")
        else:  # fallback to inline text content
            response = HttpResponse(job.content, content_type=job.content_type or "text/csv")
        response["Content-Disposition"] = f'attachment; filename="{job.file_name or "export"}"'
        return response


class ApproverDelegationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ApproverDelegation
        fields = ["id", "context", "delegator", "delegate", "starts_at", "ends_at", "reason", "revoked_at"]
        read_only_fields = ["delegator", "revoked_at"]


class ApproverDelegationViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = ApproverDelegationSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return ApproverDelegation.objects.filter(context__in=_visible_contexts(self.request.user))

    def perform_create(self, serializer):
        from apps.core.models import Membership
        from apps.core.services.workflows import APPROVER_ROLES

        context = serializer.validated_data.get("context")
        if context is None or not _visible_contexts(self.request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        membership = Membership.objects.filter(
            context=context, user=self.request.user, state=Membership.State.ACTIVE
        ).first()
        if membership is None or membership.role not in APPROVER_ROLES:
            raise PermissionError("Only approver/finance/admin/owner roles may create delegations.")
        delegate = serializer.validated_data.get("delegate")
        if not Membership.objects.filter(context=context, user=delegate, state=Membership.State.ACTIVE).exists():
            raise ValueError("Delegate must be an active member of this context.")
        serializer.save(delegator=self.request.user)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        from django.utils import timezone

        delegation = self.get_object()
        if delegation.delegator_id != request.user.id:
            raise PermissionError("Only the delegator can revoke a delegation.")
        if delegation.revoked_at is None:
            delegation.revoked_at = timezone.now()
            delegation.save(update_fields=["revoked_at", "updated_at"])
        return Response(ApproverDelegationSerializer(delegation).data)


class MembershipSerializer(serializers.ModelSerializer):
    class Meta:
        model = Membership
        fields = ["id", "context", "user", "role", "state", "created_at"]


class MembershipViewSet(viewsets.ModelViewSet):
    """Owner/admin-gated membership management (invite/add, role changes,
    suspend/remove). Removal is a state change, preserving audit identity."""

    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = MembershipSerializer

    def _admin_contexts(self):
        return Context.objects.filter(
            memberships__user=self.request.user,
            memberships__state=Membership.State.ACTIVE,
            memberships__role__in=ADMIN_ROLES,
        ).distinct()

    def get_queryset(self):
        return Membership.objects.filter(context__in=self._admin_contexts()).select_related("context", "user")

    def perform_create(self, serializer):
        from apps.core.services.access import assert_membership_role_change

        context = serializer.validated_data.get("context")
        _require_admin(self.request.user, context)
        assert_membership_role_change(self.request.user, context, serializer.validated_data.get("role"))
        serializer.save()

    def perform_update(self, serializer):
        from apps.core.services.access import assert_membership_role_change

        _require_admin(self.request.user, serializer.instance.context)
        assert_membership_role_change(
            self.request.user,
            serializer.instance.context,
            serializer.validated_data.get("role", serializer.instance.role),
            target_membership=serializer.instance,
        )
        serializer.save()

    def perform_destroy(self, instance):
        from apps.core.services.access import assert_membership_role_change

        _require_admin(self.request.user, instance.context)
        assert_membership_role_change(
            self.request.user, instance.context, instance.role, target_membership=instance, removing=True
        )
        instance.state = Membership.State.REMOVED
        instance.save(update_fields=["state", "updated_at"])


def register(router) -> None:
    router.register("categories", CategoryViewSet, basename="category")
    router.register("tags", TagViewSet, basename="tag")
    router.register("projects", ProjectViewSet, basename="project")
    router.register("cost-centers", CostCenterViewSet, basename="costcenter")
    router.register("merchants", MerchantViewSet, basename="merchant")
    router.register("budgets", BudgetViewSet, basename="budget")
    router.register("receipts", ReceiptViewSet, basename="receipt")
    router.register("receipt-captures", ReceiptCaptureViewSet, basename="receiptcapture")
    router.register("duplicates", DuplicateCandidateViewSet, basename="duplicate")
    router.register("reimbursement-batches", ReimbursementBatchViewSet, basename="reimbursementbatch")
    router.register("notifications", NotificationViewSet, basename="notification")
    router.register("notification-preferences", NotificationPreferenceViewSet, basename="notificationpreference")
    router.register("exports", ExportJobViewSet, basename="export")
    router.register("delegations", ApproverDelegationViewSet, basename="delegation")
    router.register("memberships", MembershipViewSet, basename="membership")
