"""Primary REST/JSON API endpoints for expenses and orgs."""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter

from apps.core.authentication import HasTokenScope
from apps.core.services.support import expense_timeline

from apps.core.models import APIToken, Context, Expense, LedgerEntry, Settlement, Split
from apps.core.selectors import member_balances, simplified_debts
from apps.core import reports as report_selectors
from apps.core.services.expenses import (
    ExpenseInput,
    create_expense,
    discard_draft,
    resubmit_expense,
    submit_expense,
    update_expense,
    void_expense,
)
from apps.core.services.settlements import SettlementInput, record_settlement, reverse_settlement
from apps.core.services.workflows import approve_expense, reimburse, reject, request_more_info


class ContextSerializer(serializers.ModelSerializer):
    class Meta:
        model = Context
        fields = ["id", "type", "name", "base_currency", "status", "created_at"]


class SplitSerializer(serializers.ModelSerializer):
    participant = serializers.StringRelatedField()

    class Meta:
        model = Split
        fields = ["participant", "method", "shares", "allocated_amount", "allocation_rank"]


class ExpenseSerializer(serializers.ModelSerializer):
    splits = SplitSerializer(many=True, read_only=True)

    class Meta:
        model = Expense
        fields = [
            "id",
            "context",
            "payer",
            "date",
            "description",
            "memo",
            "merchant",
            "category",
            "project",
            "cost_center",
            "tags",
            "original_amount",
            "original_currency",
            "fx_rate",
            "converted_amount",
            "context_base_currency",
            "status",
            "splits",
        ]
        read_only_fields = [
            "context",
            "payer",
            "original_amount",
            "original_currency",
            "fx_rate",
            "converted_amount",
            "context_base_currency",
            "status",
        ]


class ExpenseCreateSerializer(serializers.Serializer):
    context = serializers.PrimaryKeyRelatedField(queryset=Context.objects.none())
    description = serializers.CharField(max_length=240)
    amount = serializers.DecimalField(max_digits=15, decimal_places=3, min_value=Decimal("0.001"))
    currency = serializers.CharField(max_length=3)
    date = serializers.DateField()
    memo = serializers.CharField(required=False, allow_blank=True)
    category_id = serializers.IntegerField(required=False, allow_null=True)
    merchant_id = serializers.IntegerField(required=False, allow_null=True)
    project_id = serializers.IntegerField(required=False, allow_null=True)
    cost_center_id = serializers.IntegerField(required=False, allow_null=True)
    tag_ids = serializers.ListField(child=serializers.IntegerField(), required=False)
    split_method = serializers.ChoiceField(
        choices=[Split.Method.EQUAL, Split.Method.SHARES, Split.Method.EXACT], default=Split.Method.EQUAL
    )
    participant_ids = serializers.ListField(child=serializers.IntegerField(), required=False)
    shares = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False)
    exact_amounts = serializers.DictField(
        child=serializers.DecimalField(max_digits=15, decimal_places=3), required=False
    )
    submit = serializers.BooleanField(default=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None:
            self.fields["context"].queryset = Context.objects.visible_to(request.user)

    def _belongs(self, model, obj_id, context) -> bool:
        return model.objects.filter(pk=obj_id, context=context).exists()

    def validate(self, attrs):
        if attrs.get("amount") is not None and attrs["amount"] <= 0:
            raise serializers.ValidationError({"amount": "Amount must be positive."})
        if attrs.get("split_method") == Split.Method.SHARES:
            participants = attrs.get("participant_ids") or []
            shares = attrs.get("shares") or []
            if not shares or len(shares) != len(participants):
                raise serializers.ValidationError({"shares": "Shares must match participant_ids for a shares split."})
        if attrs.get("split_method") == Split.Method.EXACT and not attrs.get("exact_amounts"):
            raise serializers.ValidationError(
                {"exact_amounts": "Exact splits require exact_amounts {user_id: amount}."}
            )
        for key in attrs.get("exact_amounts") or {}:
            if not str(key).isdigit():
                raise serializers.ValidationError({"exact_amounts": f"Keys must be integer user ids, got '{key}'."})
        for key, value in (attrs.get("exact_amounts") or {}).items():
            if value <= 0:
                raise serializers.ValidationError(
                    {"exact_amounts": f"Amount for user {key} must be positive."}
                )
        # Dimensions must belong to the same context (deny cross-context ids).
        from apps.core.models import Category, CostCenter, Merchant, Project, Tag

        context = attrs.get("context")
        checks = [
            ("category_id", Category),
            ("merchant_id", Merchant),
            ("project_id", Project),
            ("cost_center_id", CostCenter),
        ]
        for field, model in checks:
            value = attrs.get(field)
            if value is not None and not self._belongs(model, value, context):
                raise serializers.ValidationError({field: "Does not belong to the selected context."})
        for tag_id in attrs.get("tag_ids") or []:
            if not self._belongs(Tag, tag_id, context):
                raise serializers.ValidationError({"tag_ids": f"Tag {tag_id} does not belong to the selected context."})
        return attrs


class LedgerEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = LedgerEntry
        fields = ["id", "context", "account_ref", "amount", "entry_type", "source_type", "source_id", "created_at"]


class SettlementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Settlement
        fields = [
            "id",
            "context",
            "payer",
            "payee",
            "original_amount",
            "original_currency",
            "fx_rate",
            "converted_amount",
            "realized_fx_difference",
            "reversed_at",
            "created_at",
        ]
        read_only_fields = ["fx_rate", "converted_amount", "realized_fx_difference", "reversed_at"]


class SettlementCreateSerializer(serializers.Serializer):
    context = serializers.PrimaryKeyRelatedField(queryset=Context.objects.none())
    payer = serializers.IntegerField()
    payee = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=15, decimal_places=3)
    currency = serializers.CharField(max_length=3)
    clears_base_amount = serializers.DecimalField(max_digits=15, decimal_places=3, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request is not None:
            self.fields["context"].queryset = Context.objects.visible_to(request.user)


class APITokenSerializer(serializers.ModelSerializer):
    class Meta:
        model = APIToken
        fields = ["id", "name", "prefix", "scopes", "last_used_at", "revoked_at", "created_at"]


class ContextViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ContextSerializer
    permission_classes = [IsAuthenticated, HasTokenScope]

    def get_queryset(self):
        return Context.objects.visible_to(self.request.user)

    @action(detail=True, methods=["get"])
    def balances(self, request, pk=None):
        return Response(list(member_balances(self.get_object())))

    @action(detail=True, methods=["get"], url_path="settlement-suggestions")
    def settlement_suggestions(self, request, pk=None):
        return Response(simplified_debts(self.get_object()))

    @action(detail=True, methods=["get"], url_path="report")
    def report(self, request, pk=None):
        context = self.get_object()
        if context.type == Context.Type.BUSINESS:
            return Response(report_selectors.business_summary(context))
        if context.type == Context.Type.GROUP:
            return Response(report_selectors.group_report(context))
        return Response(report_selectors.personal_monthly_report(context))


class ExpenseViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    # No raw PUT/PATCH/DELETE: expenses are immutable except through the service
    # layer (draft edit / discard / void), preserving ledger integrity.
    http_method_names = ["get", "post", "head", "options"]

    def get_serializer_class(self):
        if self.action == "create":
            return ExpenseCreateSerializer
        return ExpenseSerializer

    def get_queryset(self):
        return (
            Expense.objects.filter(context__in=Context.objects.visible_to(self.request.user))
            .select_related("context", "payer")
            .prefetch_related("splits__participant", "tags")
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        expense = create_expense(
            ExpenseInput(
                context=data["context"],
                payer_id=request.user.id,
                created_by_id=request.user.id,
                description=data["description"],
                amount=data["amount"],
                currency=data["currency"],
                date=data["date"],
                memo=data.get("memo", ""),
                category_id=data.get("category_id"),
                merchant_id=data.get("merchant_id"),
                project_id=data.get("project_id"),
                cost_center_id=data.get("cost_center_id"),
                tag_ids=data.get("tag_ids"),
                split_method=data.get("split_method", Split.Method.EQUAL),
                participant_ids=data.get("participant_ids") or [request.user.id],
                shares=data.get("shares"),
                exact_amounts={int(k): v for k, v in (data.get("exact_amounts") or {}).items()},
                source="api",
            ),
            submit=data["submit"],
        )
        return Response(ExpenseSerializer(expense, context={"request": request}).data, status=201)

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        expense = submit_expense(self.get_object(), request.user)
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        expense = approve_expense(self.get_object(), request.user)
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        expense = reject(self.get_object(), request.user, request.data.get("reason", ""))
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def reimburse(self, request, pk=None):
        expense = reimburse(self.get_object(), request.user)
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="needs-info")
    def needs_info(self, request, pk=None):
        expense = request_more_info(self.get_object(), request.user, request.data.get("reason", ""))
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def resubmit(self, request, pk=None):
        expense = resubmit_expense(self.get_object(), request.user)
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"], url_path="update-draft")
    def update_draft(self, request, pk=None):
        expense = self.get_object()
        serializer = ExpenseCreateSerializer(data=request.data, partial=True, context={"request": request})
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data
        changes = {
            k: validated[k]
            for k in validated
            if k
            in {
                "description",
                "memo",
                "amount",
                "currency",
                "date",
                "category_id",
                "merchant_id",
                "project_id",
                "cost_center_id",
                "tag_ids",
                "split_method",
                "participant_ids",
                "shares",
                "exact_amounts",
            }
        }
        if "context" in validated:
            del changes["context"]
        if "exact_amounts" in changes and changes["exact_amounts"]:
            changes["exact_amounts"] = {int(k): v for k, v in changes["exact_amounts"].items()}
        expense = update_expense(expense, request.user, changes)
        return Response(ExpenseSerializer(expense, context={"request": request}).data)

    @action(detail=True, methods=["post"])
    def discard(self, request, pk=None):
        discard_draft(self.get_object(), request.user)
        return Response(status=204)

    @action(detail=True, methods=["post"], url_path="approve-step")
    def approve_step(self, request, pk=None):
        from apps.core.services.approvals_chain import approve_step

        return Response(approve_step(self.get_object(), request.user))

    @action(detail=True, methods=["post"])
    def void(self, request, pk=None):
        expense = void_expense(self.get_object(), request.user, request.data.get("reason", "Voided through API"))
        return Response(ExpenseSerializer(expense, context={"request": request}).data)


class SettlementViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, HasTokenScope]
    http_method_names = ["get", "post", "head", "options"]

    def get_serializer_class(self):
        if self.action == "create":
            return SettlementCreateSerializer
        return SettlementSerializer

    def get_queryset(self):
        return Settlement.objects.filter(context__in=Context.objects.visible_to(self.request.user))

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        settlement = record_settlement(
            SettlementInput(
                context=data["context"],
                payer_id=data["payer"],
                payee_id=data["payee"],
                amount=data["amount"],
                currency=data["currency"],
                recorded_by_id=request.user.id,
                clears_base_amount=data.get("clears_base_amount"),
            )
        )
        return Response(SettlementSerializer(settlement).data, status=201)

    @action(detail=True, methods=["post"])
    def reverse(self, request, pk=None):
        settlement = reverse_settlement(self.get_object(), request.user, request.data.get("reason", ""))
        return Response(SettlementSerializer(settlement).data)


class LedgerEntryViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = LedgerEntrySerializer
    permission_classes = [IsAuthenticated, HasTokenScope]

    def get_queryset(self):
        return LedgerEntry.objects.filter(context__in=Context.objects.visible_to(self.request.user))


class APITokenViewSet(viewsets.ModelViewSet):
    serializer_class = APITokenSerializer
    permission_classes = [IsAuthenticated, HasTokenScope]
    http_method_names = ["get", "post", "head", "options"]

    def get_queryset(self):
        return APIToken.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        name = request.data.get("name", "api-token")
        scopes = request.data.get("scopes", "read,write")
        token, raw_key = APIToken.issue(request.user, name, scopes=scopes)
        data = APITokenSerializer(token).data
        data["key"] = raw_key  # shown exactly once
        response = Response(data, status=status.HTTP_201_CREATED)
        # Never let the idempotency layer cache/replay this secret-bearing body.
        response["X-Idempotency-Store"] = "off"
        return response

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        from django.utils import timezone

        token = self.get_object()
        if token.revoked_at is None:
            token.revoked_at = timezone.now()
            token.save(update_fields=["revoked_at", "updated_at"])
        return Response(APITokenSerializer(token).data)


api_router = DefaultRouter()
api_router.register("contexts", ContextViewSet, basename="context")
api_router.register("expenses", ExpenseViewSet, basename="expense")
api_router.register("settlements", SettlementViewSet, basename="settlement")
api_router.register("ledger", LedgerEntryViewSet, basename="ledger")
api_router.register("api-tokens", APITokenViewSet, basename="apitoken")

# Register the additional subsystem viewsets (taxonomy, receipts, duplicates,
# budgets, reimbursement batches, notifications, exports).
from apps.core.api_extra import register as _register_extra  # noqa: E402
from apps.core.api_billing import register as _register_billing  # noqa: E402
from apps.core.api_plg import register as _register_plg  # noqa: E402
from apps.core.api_depth import register as _register_depth  # noqa: E402

_register_extra(api_router)
_register_billing(api_router)
_register_plg(api_router)
_register_depth(api_router)


@api_view(["get"])
@permission_classes([IsAuthenticated, HasTokenScope])
def support_expense_timeline(request, pk):
    """Audited, read-only support lookup. Requires a support_readonly org role
    and a `reason` query parameter."""
    data = expense_timeline(request.user, pk, request.query_params.get("reason", ""))
    return Response(data)


@login_required
def openapi_schema(request):
    from apps.core.services.openapi_schema import build_openapi_paths

    if not settings.DEBUG and not request.user.is_staff:
        return JsonResponse({"detail": "Forbidden"}, status=403)
    return JsonResponse(
        {
            "openapi": "3.0.0",
            "info": {"title": "Unified Expense Tracker API", "version": "v1"},
            "paths": build_openapi_paths(api_router),
        }
    )
