"""Django admin registrations for core models."""

from django.contrib import admin

from apps.core import models


@admin.register(models.LedgerEntry)
class LedgerEntryAdmin(admin.ModelAdmin):
    list_display = ("context", "account_ref", "amount", "entry_type", "source_type", "source_id", "created_at")
    list_filter = ("entry_type", "context")
    search_fields = ("account_ref", "source_id")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


for model in [
    models.Organization,
    models.Workspace,
    models.Context,
    models.Membership,
    models.PersonalLedger,
    models.SharedGroup,
    models.BusinessUnit,
    models.Category,
    models.Merchant,
    models.Receipt,
    models.Expense,
    models.Split,
    models.Settlement,
    models.Budget,
    models.PolicySet,
    models.PolicyEvaluation,
    models.ApprovalTransition,
    models.AuditLog,
    models.OutboxEvent,
    models.FxRate,
    models.APIToken,
    models.IdempotencyRecord,
    models.Tag,
    models.Project,
    models.CostCenter,
    models.MerchantAlias,
    models.VendorNormalizationRule,
    models.ReceiptCapture,
    models.DuplicateExpenseCandidate,
    models.ApproverDelegation,
    models.ReimbursementBatch,
    models.NotificationPreference,
    models.NotificationTemplate,
    models.NotificationDelivery,
    models.ExportJob,
    models.OrganizationMembership,
    models.SupportAccessLog,
    models.Plan,
    models.Subscription,
    models.Invoice,
    models.Invitation,
    models.SSOConnection,
    models.AccountingConnection,
    models.AccountingSyncLog,
    models.BankConnection,
    models.BankTransaction,
    models.Payment,
    models.WebhookEndpoint,
    models.WebhookDelivery,
    models.GuestSettleLink,
    models.Referral,
    models.AccountCredit,
    models.ActivationEvent,
    models.VendorDirectory,
    models.AnomalyFlag,
    models.ApprovalRule,
    models.ApprovalStep,
    models.SpendRequest,
    models.PurchaseOrder,
    models.Card,
    models.CardAuthorization,
    models.AccountingPeriod,
    models.RateSchedule,
    models.EncryptedSecret,
    models.SubscriptionSpend,
    models.MarketplaceApp,
    models.AppInstallation,
]:
    admin.site.register(model)
