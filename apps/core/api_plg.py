"""Product-led growth (PLG) related API endpoints."""

from __future__ import annotations

import base64
from decimal import Decimal

from django.http import Http404
from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.core.api_extra import _require_admin, _visible_contexts
from apps.core.authentication import HasTokenScope
from apps.core.models import (
    AccountingConnection,
    BankConnection,
    BankTransaction,
    Context,
    Expense,
    Invitation,
    Payment,
    WebhookEndpoint,
)
from apps.core.services import accounting, assistant, bankfeed, invitations, pay
from apps.core.services.access import require_org_admin
from apps.core.services.billing import require_feature

# ------------------------------------------------------------------ invitations


class InvitationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invitation
        fields = ["id", "context", "email", "role", "status", "expires_at", "created_at"]
        read_only_fields = ["status", "expires_at"]


class InvitationViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = InvitationSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Invitation.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        context = Context.objects.filter(pk=request.data.get("context")).first()
        _require_admin(request.user, context)
        inv = invitations.invite_member(
            context, request.data.get("email", ""), request.data.get("role", "member"), request.user
        )
        return Response(InvitationSerializer(inv).data, status=201)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        inv = self.get_object()
        _require_admin(request.user, inv.context)
        return Response(InvitationSerializer(invitations.revoke_invitation(inv, request.user)).data)


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def accept_invitation(request):
    membership = invitations.accept_invitation(request.data.get("token", ""), request.user)
    return Response({"context": membership.context_id, "role": membership.role, "state": membership.state}, status=201)


# ------------------------------------------------------------------ ingest


@api_view(["post"])
@permission_classes([AllowAny])
def inbound_email(request):
    """Inbound-email webhook (Postmark/SendGrid-shaped) or authenticated ingest."""
    from django.conf import settings

    from apps.core.models import Membership
    from apps.core.services.ingest import ingest_receipt_email

    webhook_secret = getattr(settings, "INBOUND_EMAIL_WEBHOOK_SECRET", "")
    provided = request.headers.get("X-Webhook-Secret", "")
    using_webhook = bool(webhook_secret and provided == webhook_secret)
    if not using_webhook and not getattr(request.user, "is_authenticated", False):
        if not settings.DEBUG and not webhook_secret:
            return Response({"detail": "Inbound email webhook is not configured."}, status=503)
        if webhook_secret:
            return Response({"detail": "Invalid webhook secret."}, status=401)
        return Response({"detail": "Authentication required."}, status=401)

    context = Context.objects.filter(pk=request.data.get("context")).first()
    if context is None:
        raise Context.DoesNotExist("context not found")
    sender_email = (request.data.get("sender_email") or getattr(request.user, "email", "") or "").strip()
    if using_webhook:
        if not sender_email:
            return Response({"detail": "sender_email is required."}, status=400)
        if not Membership.objects.filter(
            context=context, user__email__iexact=sender_email, state=Membership.State.ACTIVE
        ).exists():
            raise PermissionError("sender_email is not an active member of this context.")
    else:
        if not _visible_contexts(request.user).filter(pk=context.pk).exists():
            raise Context.DoesNotExist("context not found")
        if not request.user.email or sender_email.lower() != request.user.email.lower():
            raise PermissionError("sender_email must match the authenticated user.")
    content = base64.b64decode(request.data.get("content_base64", "")) if request.data.get("content_base64") else b""
    result = ingest_receipt_email(
        context,
        sender_email,
        request.data.get("filename", "receipt.png"),
        request.data.get("content_type", "image/png"),
        content,
        text_hint=request.data.get("text_hint", ""),
    )
    return Response(result, status=201)


# ------------------------------------------------------------------ accounting


class AccountingConnectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AccountingConnection
        fields = ["id", "organization", "provider", "is_active", "last_sync_at", "created_at"]


class AccountingConnectionViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = AccountingConnectionSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        from apps.core.services.org import visible_organizations

        return AccountingConnection.objects.filter(organization__in=visible_organizations(self.request.user))

    def perform_create(self, serializer):
        organization = serializer.validated_data.get("organization")
        require_org_admin(self.request.user, organization)
        serializer.save()

    @action(detail=True, methods=["post"])
    def sync(self, request, pk=None):
        connection = self.get_object()
        context = Context.objects.filter(pk=request.data.get("context")).first()
        if context is None:
            raise Http404("Context not found.")
        org_id = getattr(getattr(getattr(context, "business_unit", None), "workspace", None), "organization_id", None)
        if org_id != connection.organization_id:
            raise PermissionError("Context does not belong to this accounting connection's organization.")
        require_org_admin(request.user, connection.organization)
        require_feature(context, "accounting_sync")
        count = accounting.sync_context(connection, context)
        return Response({"synced": count})


# ------------------------------------------------------------------ bank feed


class BankTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankTransaction
        fields = [
            "id",
            "external_id",
            "date",
            "amount",
            "currency",
            "description",
            "merchant_name",
            "matched_expense",
            "status",
        ]


class BankConnectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankConnection
        fields = ["id", "context", "provider", "institution", "is_active", "created_at"]


class BankConnectionViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = BankConnectionSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return BankConnection.objects.filter(context__in=_visible_contexts(self.request.user))

    def perform_create(self, serializer):
        context = serializer.validated_data.get("context")
        require_feature(context, "bank_feed")
        _require_admin(self.request.user, context)
        serializer.save()

    @action(detail=True, methods=["post"])
    def sync(self, request, pk=None):
        connection = self.get_object()
        _require_admin(request.user, connection.context)
        return Response({"imported": bankfeed.sync_transactions(connection)})

    @action(detail=True, methods=["post"], url_path="auto-match")
    def auto_match(self, request, pk=None):
        connection = self.get_object()
        _require_admin(request.user, connection.context)
        return Response({"matched": bankfeed.auto_match(connection)})

    @action(detail=True, methods=["get"])
    def transactions(self, request, pk=None):
        txns = self.get_object().transactions.all().order_by("date", "id")
        return Response(BankTransactionSerializer(txns, many=True).data)


# ------------------------------------------------------------------ payments


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = [
            "id",
            "kind",
            "context",
            "from_user",
            "to_user",
            "amount",
            "currency",
            "status",
            "gateway_ref",
            "created_at",
        ]


class SettleUpSerializer(serializers.Serializer):
    context = serializers.IntegerField()
    payer = serializers.IntegerField()
    payee = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=15, decimal_places=3)
    currency = serializers.CharField(max_length=3, required=False, allow_blank=True)
    idempotency_key = serializers.CharField(max_length=64, required=False, allow_blank=True)


class PaymentViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = PaymentSerializer

    def get_queryset(self):
        return Payment.objects.filter(context__in=_visible_contexts(self.request.user)).order_by("-id")

    @action(detail=False, methods=["post"], url_path="settle-up")
    def settle_up(self, request):
        serializer = SettleUpSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        context = Context.objects.filter(pk=data["context"]).first()
        if context is None or not _visible_contexts(request.user).filter(pk=context.pk).exists():
            raise Http404("Context not found.")
        currency = (data.get("currency") or context.base_currency).upper()
        payment = pay.settle_up(
            context,
            data["payer"],
            data["payee"],
            data["amount"],
            currency,
            request.user,
            idempotency_key=data.get("idempotency_key") or "",
        )
        return Response(PaymentSerializer(payment).data, status=201)

    @action(detail=False, methods=["post"])
    def payout(self, request):
        expense = (
            Expense.objects.filter(
                pk=request.data.get("expense"),
                context__in=_visible_contexts(request.user),
            )
            .select_related("context")
            .first()
        )
        if expense is None:
            raise Http404("Expense not found.")
        payment = pay.payout_reimbursement(expense, request.user)
        return Response(PaymentSerializer(payment).data, status=201)


# ------------------------------------------------------------------ webhooks


class WebhookEndpointSerializer(serializers.ModelSerializer):
    class Meta:
        model = WebhookEndpoint
        fields = ["id", "context", "url", "topics", "is_active", "created_at"]


class WebhookEndpointViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = WebhookEndpointSerializer

    def get_queryset(self):
        return WebhookEndpoint.objects.filter(created_by=self.request.user)

    def _validate_context(self, context) -> None:
        if context is None:
            raise serializers.ValidationError({"context": "A context is required."})
        if not _visible_contexts(self.request.user).filter(pk=context.pk).exists():
            raise PermissionError("Not authorized for this context.")
        _require_admin(self.request.user, context)
        require_feature(context, "webhooks")

    def perform_create(self, serializer):
        context = serializer.validated_data.get("context")
        self._validate_context(context)
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        context = serializer.validated_data.get("context", serializer.instance.context)
        self._validate_context(context)
        serializer.save()


# ------------------------------------------------------------------ assistant


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def assistant_ask(request):
    return Response(assistant.ask(request.user, request.data.get("question", "")))


def register(router) -> None:
    router.register("invitations", InvitationViewSet, basename="invitation")
    router.register("accounting-connections", AccountingConnectionViewSet, basename="accountingconnection")
    router.register("bank-connections", BankConnectionViewSet, basename="bankconnection")
    router.register("payments", PaymentViewSet, basename="payment")
    router.register("webhook-endpoints", WebhookEndpointViewSet, basename="webhookendpoint")
