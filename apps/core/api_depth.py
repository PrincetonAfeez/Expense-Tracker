"""Deeper/extended API endpoints for advanced features."""

from __future__ import annotations

from rest_framework import serializers, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.api_extra import _require_admin, _visible_contexts
from apps.core.authentication import HasTokenScope
from apps.core.models import (
    AnomalyFlag,
    Card,
    Context,
    MarketplaceApp,
    Organization,
    PurchaseOrder,
    SpendRequest,
    SubscriptionSpend,
)
from apps.core.services import compliance, finops, growth, intelligence, marketplace, money_depth
from apps.core.services.billing import require_feature


def _ctx(pk, user):
    ctx = Context.objects.filter(pk=pk).first()
    if ctx is None or not _visible_contexts(user).filter(pk=ctx.pk).exists():
        raise Context.DoesNotExist("context not found")
    return ctx


# ---- spend requests --------------------------------------------------------


class SpendRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = SpendRequest
        fields = ["id", "context", "requester", "amount", "currency", "justification", "status", "created_at"]
        read_only_fields = ["requester", "status"]


class SpendRequestViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = SpendRequestSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return SpendRequest.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        from decimal import Decimal

        ctx = _ctx(request.data.get("context"), request.user)  # scopes to visible contexts
        sr = money_depth.create_spend_request(
            ctx,
            request.user,
            Decimal(str(request.data.get("amount", "0"))),
            request.data.get("currency", ctx.base_currency),
            request.data.get("justification", ""),
        )
        return Response(SpendRequestSerializer(sr).data, status=201)

    @action(detail=True, methods=["post"])
    def decide(self, request, pk=None):
        sr = money_depth.decide_spend_request(self.get_object(), request.user, bool(request.data.get("approved")))
        return Response(SpendRequestSerializer(sr).data)


# ---- purchase orders -------------------------------------------------------


class PurchaseOrderSerializer(serializers.ModelSerializer):
    class Meta:
        model = PurchaseOrder
        fields = [
            "id",
            "context",
            "number",
            "vendor_name",
            "amount",
            "currency",
            "status",
            "matched_expense",
            "created_at",
        ]
        read_only_fields = ["status", "matched_expense"]


class PurchaseOrderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = PurchaseOrderSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return PurchaseOrder.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        ctx = _ctx(request.data.get("context"), request.user)
        _require_admin(request.user, ctx)
        po = money_depth.create_purchase_order(
            ctx,
            request.user,
            request.data["number"],
            request.data["vendor_name"],
            request.data["amount"],
            request.data.get("currency", "USD"),
        )
        return Response(PurchaseOrderSerializer(po).data, status=201)

    @action(detail=True, methods=["post"])
    def match(self, request, pk=None):
        po = self.get_object()
        _require_admin(request.user, po.context)
        return Response(money_depth.three_way_match(po))


# ---- cards -----------------------------------------------------------------


class CardSerializer(serializers.ModelSerializer):
    class Meta:
        model = Card
        fields = [
            "id",
            "context",
            "holder",
            "last4",
            "spend_limit",
            "per_txn_limit",
            "blocked_mccs",
            "status",
            "created_at",
        ]
        read_only_fields = ["last4", "status"]


class CardViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = CardSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Card.objects.filter(context__in=_visible_contexts(self.request.user))

    def create(self, request, *args, **kwargs):
        from decimal import Decimal

        ctx = _ctx(request.data.get("context"), request.user)
        require_feature(ctx, "cards")
        _require_admin(request.user, ctx)
        card = money_depth.issue_card(
            ctx,
            request.user,
            spend_limit=Decimal(str(request.data.get("spend_limit", "1000"))),
            per_txn_limit=Decimal(str(request.data.get("per_txn_limit", "500"))),
            blocked_mccs=request.data.get("blocked_mccs", []),
        )
        return Response(CardSerializer(card).data, status=201)

    @action(detail=True, methods=["post"])
    def authorize(self, request, pk=None):
        from decimal import Decimal

        card = self.get_object()
        _require_admin(request.user, card.context)  # card operations are finance/admin
        auth = money_depth.authorize(
            card,
            Decimal(str(request.data["amount"])),
            request.data.get("merchant_name", ""),
            request.data.get("mcc", ""),
        )
        return Response({"decision": auth.decision, "reason": auth.reason, "id": auth.id})


# ---- anomalies -------------------------------------------------------------


class AnomalyFlagSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnomalyFlag
        fields = ["id", "expense", "code", "severity", "detail", "status", "created_at"]


class AnomalyFlagViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = AnomalyFlagSerializer

    def get_queryset(self):
        return AnomalyFlag.objects.filter(expense__context__in=_visible_contexts(self.request.user)).order_by("-id")

    @action(detail=True, methods=["post"])
    def resolve(self, request, pk=None):
        flag = self.get_object()
        _require_admin(request.user, flag.expense.context)
        status = request.data.get("status", AnomalyFlag.Status.DISMISSED)
        if status not in AnomalyFlag.Status.values:
            from rest_framework.exceptions import ValidationError

            raise ValidationError({"status": f"Invalid status; expected one of {AnomalyFlag.Status.values}."})
        flag.status = status
        flag.resolved_by = request.user
        flag.save(update_fields=["status", "resolved_by", "updated_at"])
        return Response(AnomalyFlagSerializer(flag).data)


# ---- subscriptions (SaaS spend) -------------------------------------------


class SubscriptionSpendSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubscriptionSpend
        fields = [
            "id",
            "context",
            "merchant_name",
            "cadence",
            "amount",
            "currency",
            "occurrences",
            "last_seen",
            "status",
        ]


class SubscriptionSpendViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = SubscriptionSpendSerializer

    def get_queryset(self):
        return SubscriptionSpend.objects.filter(context__in=_visible_contexts(self.request.user))


# ---- marketplace -----------------------------------------------------------


class MarketplaceAppSerializer(serializers.ModelSerializer):
    class Meta:
        model = MarketplaceApp
        fields = ["id", "name", "slug", "description", "developer", "scopes", "is_public"]


class MarketplaceAppViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = MarketplaceAppSerializer

    def get_queryset(self):
        return MarketplaceApp.objects.filter(is_public=True)

    @action(detail=True, methods=["post"])
    def install(self, request, pk=None):
        from apps.core.models import OrganizationMembership

        org = Organization.objects.filter(pk=request.data.get("organization")).first()
        # Installing an app mints org API credentials -> owner/admin only.
        is_admin = OrganizationMembership.objects.filter(
            organization=org,
            user=request.user,
            state=OrganizationMembership.State.ACTIVE,
            role__in=[OrganizationMembership.Role.OWNER, OrganizationMembership.Role.ADMIN],
        ).exists()
        if org is None or not (request.user.is_superuser or is_admin):
            raise PermissionError("Only an organization owner/admin can install apps.")
        inst = marketplace.install_app(self.get_object(), org, request.user)
        response = Response({"installation": inst.id, "api_key": inst._raw_key}, status=201)
        response["X-Idempotency-Store"] = "off"
        return response


# ---- function endpoints ----------------------------------------------------


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def run_ap_agent(request, pk):
    ctx = _ctx(pk, request.user)
    return Response(intelligence.run_ap_agent(ctx))


@api_view(["get"])
@permission_classes([IsAuthenticated, HasTokenScope])
def forecast(request, pk):
    ctx = _ctx(pk, request.user)
    require_feature(ctx, "advanced_analytics")
    return Response(intelligence.forecast_spend(ctx))


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def lock_period(request, pk):
    from datetime import date

    ctx = _ctx(pk, request.user)
    _require_admin(request.user, ctx)
    month = date.fromisoformat(request.data["month"]) if request.data.get("month") else date.today()
    period = money_depth.lock_period(ctx, month, request.user)
    return Response({"month": str(period.month), "status": period.status})


@api_view(["get"])
@permission_classes([IsAuthenticated, HasTokenScope])
def consolidated(request, pk):
    from datetime import date

    from apps.core.services.access import require_org_admin

    org = Organization.objects.filter(pk=pk).first()
    if org is None:
        raise PermissionError("Not authorized for this organization.")
    require_org_admin(request.user, org)
    as_of = None
    raw_as_of = request.query_params.get("as_of")
    if raw_as_of:
        as_of = date.fromisoformat(raw_as_of)
    return Response(finops.consolidated_report(org, as_of=as_of))


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def tombstone_organization(request, pk):
    """Tombstone an organization (tenant offboarding). Requires owner/admin role."""
    from apps.core.models import OrganizationMembership
    from apps.core.services.org import delete_organization

    org = Organization.objects.filter(pk=pk).first()
    if org is None:
        raise PermissionError("Not authorized for this organization.")
    if not request.user.is_superuser and not OrganizationMembership.objects.filter(
        organization=org,
        user=request.user,
        state=OrganizationMembership.State.ACTIVE,
        role__in=[OrganizationMembership.Role.OWNER, OrganizationMembership.Role.ADMIN],
    ).exists():
        raise PermissionError("Only an organization owner or admin may tombstone the organization.")
    reason = (request.data.get("reason") or "").strip()
    if not reason:
        raise ValueError("A reason is required to tombstone an organization.")
    if org.status == "deleted":
        return Response({"id": org.id, "status": org.status, "deleted_at": org.deleted_at})
    org = delete_organization(org, request.user)
    return Response({"id": org.id, "status": org.status, "deleted_at": org.deleted_at})


@api_view(["get"])
@permission_classes([IsAuthenticated, HasTokenScope])
def my_referral(request):
    ref = growth.get_or_create_referral_code(request.user)
    return Response({"code": ref.code, "reward_cents": ref.reward_cents})


@api_view(["get"])
@permission_classes([IsAuthenticated])
def activation_funnel(request):
    if not request.user.is_staff:
        raise PermissionError("Staff only.")
    return Response(growth.funnel_counts())


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def gdpr_export(request):
    job = compliance.export_user_data(request.user)
    return Response({"export_id": job.id, "status": job.status, "rows": job.row_count})


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def gdpr_delete(request):
    compliance.anonymize_user(request.user)
    # The account is now inactive with a scrubbed identity — tear down any live
    # session so the browser isn't left authenticated as a deleted user.
    from django.contrib.auth import logout

    if getattr(request, "session", None) is not None:
        logout(request)
    return Response({"status": "anonymized"}, status=200)


@api_view(["post"])
@permission_classes([IsAuthenticated, HasTokenScope])
def create_guest_settle(request):
    from decimal import Decimal, InvalidOperation

    from django.contrib.auth import get_user_model
    from rest_framework.exceptions import NotFound, ValidationError

    ctx = _ctx(request.data.get("context"), request.user)
    User = get_user_model()
    try:
        payer = User.objects.get(pk=request.data["payer"])
        payee = User.objects.get(pk=request.data["payee"])
    except (KeyError, User.DoesNotExist):
        raise NotFound("Payer or payee not found.")
    try:
        amount = Decimal(str(request.data["amount"]))
    except (KeyError, InvalidOperation, TypeError):
        raise ValidationError({"amount": "A valid decimal amount is required."})
    if amount <= 0:
        raise ValidationError({"amount": "Amount must be positive."})
    try:
        link = growth.create_guest_settle_link(
            ctx, payer, payee, amount, request.data.get("currency", "USD"), request.user
        )
    except ValueError as exc:
        raise ValidationError({"amount": str(exc)})
    return Response({"token": link.token, "settle_url": f"/settle/{link.token}/"}, status=201)


def register(router) -> None:
    router.register("spend-requests", SpendRequestViewSet, basename="spendrequest")
    router.register("purchase-orders", PurchaseOrderViewSet, basename="purchaseorder")
    router.register("cards", CardViewSet, basename="card")
    router.register("anomalies", AnomalyFlagViewSet, basename="anomaly")
    router.register("saas-subscriptions", SubscriptionSpendViewSet, basename="subscriptionspend")
    router.register("marketplace", MarketplaceAppViewSet, basename="marketplaceapp")
