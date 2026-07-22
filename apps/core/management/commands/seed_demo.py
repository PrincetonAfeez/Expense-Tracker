"""Management command to seed demo data."""

from __future__ import annotations

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import (
    Context,
    FxRate,
    Membership,
    Organization,
    PersonalLedger,
    PolicySet,
    SharedGroup,
    Workspace,
)
from apps.core.services.expenses import ExpenseInput, create_expense


class Command(BaseCommand):
    help = "Create demo users, contexts, FX rates, and expenses."

    def handle(self, *args, **options):
        User = get_user_model()
        alice, _ = User.objects.get_or_create(username="alice", defaults={"email": "alice@example.com"})
        bob, _ = User.objects.get_or_create(username="bob", defaults={"email": "bob@example.com"})
        manager, _ = User.objects.get_or_create(username="manager", defaults={"email": "manager@example.com"})
        for user in [alice, bob, manager]:
            user.set_password("password")
            user.save()

        today = timezone.localdate()
        FxRate.objects.get_or_create(
            base_currency="EUR",
            quote_currency="USD",
            rate_date=today,
            defaults={"units_quote_per_base": Decimal("1.1000000000")},
        )

        personal_ctx, _ = Context.objects.get_or_create(
            type=Context.Type.PERSONAL, name="Alice Personal", defaults={"base_currency": "USD"}
        )
        PersonalLedger.objects.get_or_create(context=personal_ctx, owner=alice)
        Membership.objects.get_or_create(context=personal_ctx, user=alice, defaults={"role": Membership.Role.OWNER})

        group_ctx, _ = Context.objects.get_or_create(
            type=Context.Type.GROUP, name="Lake Trip", defaults={"base_currency": "USD"}
        )
        SharedGroup.objects.get_or_create(context=group_ctx, defaults={"name": "Lake Trip"})
        for user in [alice, bob]:
            Membership.objects.get_or_create(context=group_ctx, user=user, defaults={"role": Membership.Role.MEMBER})

        org, _ = Organization.objects.get_or_create(slug="acme", defaults={"name": "Acme Corp"})
        workspace, _ = Workspace.objects.get_or_create(organization=org, slug="hq", defaults={"name": "HQ"})
        policy, _ = PolicySet.objects.get_or_create(name="Default business policy")
        business_ctx, _ = Context.objects.get_or_create(
            type=Context.Type.BUSINESS, name="Acme Reimbursements", defaults={"base_currency": "USD"}
        )
        from apps.core.models import BusinessUnit

        BusinessUnit.objects.get_or_create(context=business_ctx, workspace=workspace, defaults={"policy_set": policy})
        Membership.objects.get_or_create(context=business_ctx, user=alice, defaults={"role": Membership.Role.EMPLOYEE})
        Membership.objects.get_or_create(
            context=business_ctx, user=manager, defaults={"role": Membership.Role.APPROVER}
        )

        # Subsystem demo data: org roles, support user, taxonomy, budget, and
        # a merchant normalization rule.
        from apps.core.models import (
            Budget,
            Category,
            CostCenter,
            NotificationTemplate,
            OrganizationMembership,
            Project,
            VendorNormalizationRule,
        )

        support, _ = User.objects.get_or_create(username="support", defaults={"email": "support@example.com"})
        support.set_password("password")
        support.save()
        OrganizationMembership.objects.get_or_create(
            organization=org, user=manager, defaults={"role": OrganizationMembership.Role.FINANCE}
        )
        OrganizationMembership.objects.get_or_create(
            organization=org, user=support, defaults={"role": OrganizationMembership.Role.SUPPORT_READONLY}
        )
        OrganizationMembership.objects.get_or_create(
            organization=org, user=alice, defaults={"role": OrganizationMembership.Role.OWNER}
        )

        # PLG: seed plans, put Acme on the Business plan (enables approvals /
        # accounting sync / payouts / webhooks), and configure demo SSO.
        from apps.core.models import SSOConnection
        from apps.core.services.billing import ensure_plans, subscribe

        ensure_plans()
        if not hasattr(org, "subscription"):
            subscribe(org, "business", alice, trial_days=14)
        SSOConnection.objects.get_or_create(
            organization=org, provider="simulated", email_domain="example.com", defaults={"is_active": True}
        )

        food, _ = Category.objects.get_or_create(context=personal_ctx, name="Food")
        Budget.objects.get_or_create(
            context=personal_ctx, category=food, month=today.replace(day=1), defaults={"amount": Decimal("300.00")}
        )
        Project.objects.get_or_create(context=business_ctx, code="ACME-1", defaults={"name": "Acme Onboarding"})
        CostCenter.objects.get_or_create(context=business_ctx, code="CC-100", defaults={"name": "Sales"})
        VendorNormalizationRule.objects.get_or_create(pattern="UBER", defaults={"merchant_name": "Uber"})
        for topic, (subject, body) in {
            "expense.submitted": ("Expense submitted", "Expense {expense_id} was submitted."),
            "expense.approved": ("Expense approved", "Expense {expense_id} was approved."),
        }.items():
            NotificationTemplate.objects.get_or_create(topic=topic, defaults={"subject": subject, "body": body})

        if not group_ctx.expenses.exists():
            create_expense(
                ExpenseInput(
                    context=group_ctx,
                    payer_id=alice.id,
                    created_by_id=alice.id,
                    description="Groceries for lake trip",
                    amount=Decimal("91.37"),
                    currency="USD",
                    date=today,
                    participant_ids=[alice.id, bob.id],
                ),
                submit=True,
            )
        if not business_ctx.expenses.exists():
            create_expense(
                ExpenseInput(
                    context=business_ctx,
                    payer_id=alice.id,
                    created_by_id=alice.id,
                    description="Client dinner",
                    amount=Decimal("132.10"),
                    currency="USD",
                    date=today,
                    participant_ids=[alice.id],
                ),
                submit=True,
            )
        self.stdout.write(
            self.style.SUCCESS("Seeded demo data. Log in as alice/password, bob/password, or manager/password.")
        )
