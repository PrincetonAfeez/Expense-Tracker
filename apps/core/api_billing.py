"""API endpoints for billing, plans, and subscriptions."""

from __future__ import annotations

from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.core.authentication import HasTokenScope
from apps.core.models import Invoice, Organization, OrganizationMembership, Plan, Subscription
from apps.core.services import billing


def _admin_orgs(user):
    return Organization.objects.filter(
        memberships__user=user,
        memberships__state=OrganizationMembership.State.ACTIVE,
        memberships__role__in=[OrganizationMembership.Role.OWNER, OrganizationMembership.Role.ADMIN],
    ).distinct()


class PlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = Plan
        fields = ["code", "name", "price_cents", "currency", "interval", "features", "seat_limit"]


class SubscriptionSerializer(serializers.ModelSerializer):
    plan = serializers.SlugRelatedField(slug_field="code", read_only=True)

    class Meta:
        model = Subscription
        fields = ["id", "organization", "plan", "status", "trial_end", "current_period_end", "created_at"]


class InvoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invoice
        fields = ["id", "subscription", "amount_cents", "currency", "status", "period_end", "paid_at", "created_at"]


class PlanViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = PlanSerializer

    def get_queryset(self):
        billing.ensure_plans()
        return Plan.objects.filter(is_active=True).order_by("price_cents")


class SubscriptionViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = SubscriptionSerializer
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return Subscription.objects.filter(organization__in=_admin_orgs(self.request.user))

    def create(self, request, *args, **kwargs):
        org = Organization.objects.filter(pk=request.data.get("organization")).first()
        if org is None or not _admin_orgs(request.user).filter(pk=org.pk).exists():
            raise PermissionError("Only an organization owner/admin can manage billing.")
        try:
            trial_days = int(request.data.get("trial_days", 14))
        except (TypeError, ValueError):
            return Response({"trial_days": "Must be an integer."}, status=400)
        if trial_days < 0 or trial_days > 30:
            return Response({"trial_days": "Must be between 0 and 30."}, status=400)
        sub = billing.subscribe(org, request.data.get("plan_code", "pro"), request.user, trial_days=trial_days)
        return Response(SubscriptionSerializer(sub).data, status=201)

    @action(detail=True, methods=["post"], url_path="change-plan")
    def change_plan(self, request, pk=None):
        sub = billing.change_plan(self.get_object(), request.data.get("plan_code"), request.user)
        return Response(SubscriptionSerializer(sub).data)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        sub = billing.cancel_subscription(self.get_object(), request.user)
        return Response(SubscriptionSerializer(sub).data)

    @action(detail=True, methods=["post"], url_path="pay-invoice")
    def pay_invoice(self, request, pk=None):
        invoice = billing.issue_invoice(self.get_object())
        return Response(InvoiceSerializer(invoice).data)


class InvoiceViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    serializer_class = InvoiceSerializer

    def get_queryset(self):
        return Invoice.objects.filter(subscription__organization__in=_admin_orgs(self.request.user)).order_by("-id")


def register(router) -> None:
    router.register("plans", PlanViewSet, basename="plan")
    router.register("subscriptions", SubscriptionViewSet, basename="subscription")
    router.register("invoices", InvoiceViewSet, basename="invoice")
