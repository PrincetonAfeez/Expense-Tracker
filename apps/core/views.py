"""Server-rendered and HTTP views for the web app."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from apps.core.forms import ApprovalActionForm, ExpenseActionForm, ExpenseForm
from apps.core.models import Context, Membership, Split
from apps.core.models import Expense
from apps.core.selectors import active_members, dashboard_for_user, member_balances, simplified_debts
from apps.core.services.expenses import (
    ExpenseInput,
    create_expense,
    discard_draft,
    resubmit_expense,
    submit_expense,
    update_expense,
    void_expense,
)
from apps.core.services.fx import convert
from apps.core.services.splits import allocate_largest_remainder
from apps.core.services.workflows import approve_expense, reject, request_more_info


@login_required
def dashboard(request):
    return render(request, "core/dashboard.html", dashboard_for_user(request.user))


def _participants_for(context: Context, user) -> list[int]:
    """Group expenses fan out to all active members; personal and business
    (reimbursement) expenses are owed entirely to the payer."""
    if context.type == Context.Type.GROUP:
        members = list(
            Membership.objects.filter(context=context, state=Membership.State.ACTIVE).values_list("user_id", flat=True)
        )
        return members or [user.id]
    return [user.id]


def _group_members_for_form(form) -> dict:
    return {
        ctx.id: list(
            Membership.objects.filter(context=ctx, state=Membership.State.ACTIVE).values_list("user_id", "user__username")
        )
        for ctx in form.fields["context"].queryset.filter(type=Context.Type.GROUP)
    }


@login_required
def expense_create(request):
    if request.method == "POST":
        form = ExpenseForm(request.POST, user=request.user)
        if form.is_valid():
            context = form.cleaned_data["context"]
            # Optional split-builder inputs; fall back to the default fan-out.
            posted_participants = [int(x) for x in request.POST.getlist("participants") if str(x).isdigit()]
            posted_shares = [int(x) for x in request.POST.getlist("shares") if str(x).isdigit()]
            split_method = request.POST.get("split_method", "equal")
            participants = posted_participants or _participants_for(context, request.user)
            if split_method == "shares" and posted_shares and len(posted_shares) != len(participants):
                form.add_error(None, "Shares must match the number of participants for a shares split.")
            else:
                shares = (
                    posted_shares if (split_method == "shares" and len(posted_shares) == len(participants)) else None
                )
                try:
                    expense = create_expense(
                        ExpenseInput(
                            context=context,
                            payer_id=request.user.id,
                            created_by_id=request.user.id,
                            description=form.cleaned_data["description"],
                            amount=form.cleaned_data["amount"],
                            currency=form.cleaned_data["currency"],
                            date=form.cleaned_data["date"],
                            memo=form.cleaned_data["memo"],
                            category_id=form.cleaned_data["category"].pk if form.cleaned_data.get("category") else None,
                            merchant_id=form.cleaned_data["merchant"].pk if form.cleaned_data.get("merchant") else None,
                            project_id=form.cleaned_data["project"].pk if form.cleaned_data.get("project") else None,
                            cost_center_id=(
                                form.cleaned_data["cost_center"].pk if form.cleaned_data.get("cost_center") else None
                            ),
                            tag_ids=[t.pk for t in form.cleaned_data.get("tags") or []],
                            split_method=("shares" if shares else "equal"),
                            participant_ids=participants,
                            shares=shares,
                        ),
                        submit=form.cleaned_data["submit_now"],
                    )
                except PermissionError as exc:
                    form.add_error(None, str(exc))
                except ValueError as exc:
                    form.add_error(None, str(exc))
                else:
                    return redirect("expense_detail", pk=expense.pk)
    else:
        form = ExpenseForm(user=request.user)
    return render(
        request,
        "core/expense_form.html",
        {"form": form, "group_members": _group_members_for_form(form)},
    )


@login_required
def expense_detail(request, pk: int):
    expense = get_object_or_404(
        Expense.objects.select_related("context", "payer").prefetch_related("splits__participant"),
        pk=pk,
        context__in=Context.objects.visible_to(request.user),
    )
    action_form = ExpenseActionForm()
    allowed = []
    if expense.status == Expense.Status.DRAFT:
        allowed += [("submit", "Submit"), ("discard", "Discard draft")]
    if expense.status == Expense.Status.NEEDS_INFO and expense.created_by_id == request.user.id:
        allowed.append(("resubmit", "Resubmit"))
    if expense.status in {
        Expense.Status.SUBMITTED,
        Expense.Status.APPROVED,
        Expense.Status.NEEDS_INFO,
    }:
        allowed.append(("void", "Void"))
    if allowed:
        action_form.fields["action"].choices = allowed
    if request.method == "POST":
        action_form = ExpenseActionForm(request.POST)
        action_form.fields["action"].choices = allowed
        if action_form.is_valid():
            action = action_form.cleaned_data["action"]
            reason = action_form.cleaned_data.get("reason", "")
            try:
                if action == "submit":
                    submit_expense(expense, request.user)
                    messages.success(request, "Expense submitted.")
                elif action == "discard":
                    discard_draft(expense, request.user)
                    messages.success(request, "Draft discarded.")
                    return redirect("dashboard")
                elif action == "void":
                    void_expense(expense, request.user, reason)
                    messages.success(request, "Expense voided.")
                elif action == "resubmit":
                    resubmit_expense(expense, request.user)
                    messages.success(request, "Expense resubmitted for approval.")
            except (PermissionError, ValueError) as exc:
                messages.error(request, str(exc))
            else:
                return redirect("expense_detail", pk=expense.pk)
    return render(
        request,
        "core/expense_detail.html",
        {
            "expense": expense,
            "action_form": action_form,
            "can_edit_draft": expense.status == Expense.Status.DRAFT,
            "show_actions": bool(allowed),
        },
    )


@login_required
def expense_edit(request, pk: int):
    from apps.core.services.expenses import ExpenseError

    expense = get_object_or_404(
        Expense.objects.select_related("context"),
        pk=pk,
        context__in=Context.objects.visible_to(request.user),
        status=Expense.Status.DRAFT,
    )
    initial = {
        "context": expense.context,
        "description": expense.description,
        "amount": expense.original_amount,
        "currency": expense.original_currency,
        "date": expense.date,
        "memo": expense.memo,
        "category": expense.category,
        "merchant": expense.merchant,
        "project": expense.project,
        "cost_center": expense.cost_center,
    }
    if request.method == "POST":
        form = ExpenseForm(request.POST, user=request.user)
        if form.is_valid():
            data = form.cleaned_data
            try:
                update_expense(
                    expense,
                    request.user,
                    {
                        "description": data["description"],
                        "memo": data["memo"],
                        "amount": data["amount"],
                        "currency": data["currency"],
                        "date": data["date"],
                        "category_id": data["category"].pk if data.get("category") else None,
                        "merchant_id": data["merchant"].pk if data.get("merchant") else None,
                        "project_id": data["project"].pk if data.get("project") else None,
                        "cost_center_id": data["cost_center"].pk if data.get("cost_center") else None,
                        "tag_ids": [t.pk for t in data.get("tags") or []],
                    },
                )
            except (PermissionError, ExpenseError, ValueError) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Draft updated.")
                return redirect("expense_detail", pk=expense.pk)
    else:
        form = ExpenseForm(initial=initial, user=request.user)
    return render(request, "core/expense_form.html", {"form": form, "group_members": {}, "editing": True})


@login_required
def group_detail(request, pk: int):
    import uuid

    from apps.core.services import pay
    from apps.core.services.settlements import SettlementInput, record_settlement

    context = get_object_or_404(Context.objects.visible_to(request.user), pk=pk, type=Context.Type.GROUP)

    def _parse_settlement():
        try:
            payer_id = int(request.POST.get("payer_id", ""))
            payee_id = int(request.POST.get("payee_id", ""))
            amount = Decimal(request.POST.get("amount", ""))
        except (TypeError, ValueError, InvalidOperation):
            return None, "Invalid settlement details."
        currency = (request.POST.get("currency") or context.base_currency).upper()
        clears_raw = request.POST.get("clears_base_amount", "").strip()
        clears_base_amount = None
        if clears_raw:
            try:
                clears_base_amount = Decimal(clears_raw)
            except InvalidOperation:
                return None, "Invalid clears base amount."
        idempotency_key = (request.POST.get("idempotency_key") or "").strip()
        return (payer_id, payee_id, amount, currency, clears_base_amount, idempotency_key), None

    if request.method == "POST":
        parsed, parse_error = _parse_settlement()
        if parse_error:
            messages.error(request, parse_error)
        else:
            payer_id, payee_id, amount, currency, clears_base_amount, idempotency_key = parsed
            if request.POST.get("action") == "gateway_settle":
                try:
                    pay.settle_up(
                        context,
                        payer_id,
                        payee_id,
                        amount,
                        currency,
                        request.user,
                        idempotency_key=idempotency_key,
                    )
                except (PermissionError, RuntimeError, ValueError) as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, "Gateway settle-up completed.")
                    return redirect("group_detail", pk=context.pk)
            else:
                try:
                    record_settlement(
                        SettlementInput(
                            context=context,
                            payer_id=payer_id,
                            payee_id=payee_id,
                            amount=amount,
                            currency=currency,
                            recorded_by_id=request.user.id,
                            clears_base_amount=clears_base_amount,
                        )
                    )
                except (PermissionError, ValueError) as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, "Settlement recorded.")
                    return redirect("group_detail", pk=context.pk)
    suggestions = simplified_debts(context)
    for idx, item in enumerate(suggestions):
        item["idempotency_key"] = f"suggest-{idx}-{context.pk}-{item['from']}-{item['to']}-{item['amount']}"
    return render(
        request,
        "core/group_detail.html",
        {
            "context": context,
            "members": active_members(context),
            "balances": member_balances(context),
            "suggestions": suggestions,
            "manual_idempotency_key": str(uuid.uuid4()),
        },
    )


@login_required
def approval_queue(request):
    from apps.core.services.access import can_approve_expense

    base_qs = Expense.objects.filter(
        context__in=Context.objects.visible_to(request.user),
        context__type=Context.Type.BUSINESS,
        status=Expense.Status.SUBMITTED,
    ).select_related("context", "created_by")
    expenses = [e for e in base_qs if can_approve_expense(request.user, e)]
    if request.method == "POST":
        form = ApprovalActionForm(request.POST)
        expense = get_object_or_404(base_qs, pk=request.POST.get("expense_id"))
        if not can_approve_expense(request.user, expense):
            messages.error(request, "You are not authorized to act on this expense.")
        elif form.is_valid():
            try:
                if form.cleaned_data["action"] == "approve":
                    approve_expense(expense, request.user)
                elif form.cleaned_data["action"] == "needs_info":
                    request_more_info(expense, request.user, form.cleaned_data["reason"])
                else:
                    reject(expense, request.user, form.cleaned_data["reason"])
            except (PermissionError, ValueError) as exc:
                messages.error(request, str(exc))
            else:
                return redirect("approval_queue")
        return render(request, "core/approval_queue.html", {"expenses": expenses, "form": form})
    return render(request, "core/approval_queue.html", {"expenses": expenses})


@login_required
@require_POST
def split_preview(request):
    """Server-authoritative split-builder preview. Never trusts client totals:
    it recomputes the largest-remainder allocation from the amount and the
    chosen participants/shares and renders a partial."""
    from apps.core.services.fx import RateUnavailable

    context = get_object_or_404(Context.objects.visible_to(request.user), pk=request.POST.get("context"))
    currency = (request.POST.get("currency") or context.base_currency).upper()
    expense_date = request.POST.get("date") or None
    try:
        amount = Decimal(request.POST.get("amount", "0"))
    except (InvalidOperation, TypeError):
        amount = Decimal("0")
    rows, error = [], None
    if amount > 0 and currency != context.base_currency.upper():
        try:
            from datetime import date

            when = date.fromisoformat(expense_date) if expense_date else None
            amount, _ = convert(amount, currency, context.base_currency, when)
        except RateUnavailable as exc:
            error = str(exc) or f"No FX rate for {currency}->{context.base_currency}."
        except (ValueError, TypeError):
            error = "Invalid date or currency for FX conversion."
    method = request.POST.get("split_method", Split.Method.EQUAL)
    participant_ids = [int(x) for x in request.POST.getlist("participants") if str(x).isdigit()]
    if not participant_ids:
        participant_ids = [
            m
            for m in Membership.objects.filter(context=context, state=Membership.State.ACTIVE).values_list(
                "user_id", flat=True
            )
        ]
    if method == Split.Method.SHARES:
        shares = [int(x) for x in request.POST.getlist("shares") if str(x).isdigit()]
        if not shares and request.POST.get("shares"):
            shares = [int(x) for x in request.POST.get("shares", "").split(",") if str(x).strip().isdigit()]
        if len(shares) != len(participant_ids):
            weights = []
        else:
            weights = list(zip(participant_ids, shares))
    else:
        weights = [(pid, 1) for pid in participant_ids]

    if method == Split.Method.SHARES and not weights and participant_ids:
        error = "Shares must match the number of participants."
    if amount > 0 and weights and error is None:
        try:
            allocations = allocate_largest_remainder(amount, weights, context.base_currency)
            rows = [{"participant_id": a.participant_id, "amount": a.amount} for a in allocations]
        except (ValueError, AssertionError) as exc:
            error = str(exc)
    total = sum((r["amount"] for r in rows), Decimal("0.00"))
    return render(
        request,
        "core/_split_preview.html",
        {"rows": rows, "total": total, "amount": amount, "reconciles": total == amount, "error": error},
    )


def signup(request):
    """Self-serve signup: create a user + private personal ledger, then log in."""
    from django.contrib.auth import login

    from apps.core.services.invitations import InvitationError, self_serve_signup

    error = None
    if request.method == "POST":
        try:
            user, _ = self_serve_signup(
                request.POST.get("username", "").strip(),
                request.POST.get("email", "").strip(),
                request.POST.get("password", ""),
                referral_code=request.POST.get("ref", "") or request.GET.get("ref", ""),
            )
            login(request, user)
            return redirect("dashboard")
        except (InvitationError, ValueError) as exc:
            error = str(exc)
    return render(request, "registration/signup.html", {"error": error})


def sso_login(request):
    from django.contrib.auth import login

    from apps.core.services.sso import SSOError, sso_authenticate

    error = None
    if request.method == "POST":
        email = request.POST.get("email", "").strip()
        assertion = None
        if request.POST.get("id_token"):
            assertion = {"email": email, "id_token": request.POST.get("id_token"), "verified": True}
        elif request.POST.get("assertion_email"):
            assertion = {"email": request.POST.get("assertion_email", email), "verified": True}
        try:
            user, _ = sso_authenticate(email, assertion=assertion)
            login(request, user)
            return redirect("dashboard")
        except SSOError as exc:
            error = str(exc)
    return render(request, "registration/sso_login.html", {"error": error})


@login_required
def accept_invitation_web(request, token: str):
    from apps.core.services.invitations import InvitationError, accept_invitation

    try:
        membership = accept_invitation(token, request.user)
        messages.success(request, f"You've joined {membership.context.name}.")
        return redirect("dashboard")
    except InvitationError as exc:
        messages.error(request, str(exc))
        return redirect("dashboard")


@login_required
def mobile_capture(request):
    return render(request, "core/capture.html", {"contexts": Context.objects.visible_to(request.user)})


@require_GET
def pwa_manifest(request):
    return JsonResponse(
        {
            "name": "Unified Expense Tracker",
            "short_name": "Expenses",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f766e",
            "theme_color": "#0f766e",
            "icons": [],
        }
    )


@require_GET
def pwa_service_worker(request):
    from django.http import HttpResponse

    js = (
        "self.addEventListener('install',e=>self.skipWaiting());"
        "self.addEventListener('activate',e=>self.clients.claim());"
        "self.addEventListener('fetch',()=>{});"
    )
    return HttpResponse(js, content_type="application/javascript")


def guest_settle(request, token: str):
    """No-account settle: a magic link a debtor opens to pay without logging in.
    GET only *shows* a confirmation (so email/chat link prefetchers can't trigger
    a payment); the actual settle happens on POST."""
    from apps.core.models import GuestSettleLink, Payment
    from apps.core.services.growth import redeem_guest_settle_link

    payment_id = request.session.pop(f"guest_settle_ok:{token}", None)
    if payment_id:
        payment = Payment.objects.filter(pk=payment_id).first()
        if payment is not None:
            return render(request, "core/guest_settle.html", {"payment": payment, "ok": True})

    link = GuestSettleLink.objects.filter(token=token).first()
    if request.method == "POST":
        try:
            payment = redeem_guest_settle_link(token)
            request.session[f"guest_settle_ok:{token}"] = payment.id
            return redirect("guest_settle", token=token)
        except ValueError as exc:
            return render(request, "core/guest_settle.html", {"error": str(exc), "ok": False})
    # GET: safe, no side effects — render the confirm form.
    if link is None or link.status != GuestSettleLink.Status.PENDING:
        return render(request, "core/guest_settle.html", {"error": "This link is not available.", "ok": False})
    return render(request, "core/guest_settle.html", {"link": link, "confirm": True})


@require_GET
def terms(request):
    return render(request, "core/legal.html", {"title": "Terms of Service", "doc": "terms"})


@require_GET
def privacy(request):
    return render(request, "core/legal.html", {"title": "Privacy Policy", "doc": "privacy"})


@login_required
def serve_media(request, path: str):
    """Authenticated media download for production (when DEBUG=False)."""
    from pathlib import Path

    from django.conf import settings
    from django.http import FileResponse, Http404

    from apps.core.models import ExportJob, Receipt

    if settings.DEBUG:
        raise Http404()
    if path.startswith("receipts/"):
        receipt = Receipt.objects.filter(file=path, deleted_at__isnull=True).first()
        if receipt is None or not Context.objects.visible_to(request.user).filter(pk=receipt.context_id).exists():
            raise Http404()
    elif path.startswith("exports/"):
        job = ExportJob.objects.filter(file=path).select_related("context").first()
        if job is None or job.requested_by_id != request.user.id:
            raise Http404()
    else:
        raise Http404()
    media_root = Path(settings.MEDIA_ROOT).resolve()
    try:
        file_path = (media_root / path).resolve()
    except (OSError, ValueError):
        raise Http404()
    if media_root not in file_path.parents:
        raise Http404()
    if not file_path.is_file():
        raise Http404()
    return FileResponse(file_path.open("rb"))


@require_GET
def healthz(request):
    return JsonResponse({"status": "ok"})


@require_GET
def readyz(request):
    """Readiness: verify database connectivity. Returns 503 when the DB is
    unreachable so orchestrators can gate traffic."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:  # pragma: no cover - exercised only on real outages
        return JsonResponse({"status": "unavailable", "database": "down"}, status=503)
    return JsonResponse({"status": "ready", "database": "ok"})
