"""Django forms for web UI input and validation."""

from __future__ import annotations

from decimal import Decimal

from django import forms

from apps.core.models import Category, Context, CostCenter, Merchant, Project, Tag


class ExpenseForm(forms.Form):
    context = forms.ModelChoiceField(queryset=Context.objects.none())
    description = forms.CharField(max_length=240)
    amount = forms.DecimalField(max_digits=15, decimal_places=3, min_value=Decimal("0.001"))
    currency = forms.CharField(max_length=3, initial="USD")
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    memo = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    category = forms.ModelChoiceField(queryset=Category.objects.none(), required=False)
    merchant = forms.ModelChoiceField(queryset=Merchant.objects.none(), required=False)
    project = forms.ModelChoiceField(queryset=Project.objects.none(), required=False)
    cost_center = forms.ModelChoiceField(queryset=CostCenter.objects.none(), required=False)
    tags = forms.ModelMultipleChoiceField(queryset=Tag.objects.none(), required=False)
    submit_now = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            visible = Context.objects.visible_to(user)
            self.fields["context"].queryset = visible
            self.fields["category"].queryset = Category.objects.filter(context__in=visible)
            self.fields["merchant"].queryset = Merchant.objects.filter(context__in=visible)
            self.fields["project"].queryset = Project.objects.filter(context__in=visible)
            self.fields["cost_center"].queryset = CostCenter.objects.filter(context__in=visible)
            self.fields["tags"].queryset = Tag.objects.filter(context__in=visible)

    def clean(self):
        cleaned = super().clean()
        context = cleaned.get("context")
        if context is None:
            return cleaned
        for field, model in (
            ("category", Category),
            ("merchant", Merchant),
            ("project", Project),
            ("cost_center", CostCenter),
        ):
            value = cleaned.get(field)
            if value is not None and value.context_id != context.id:
                self.add_error(field, "Does not belong to the selected context.")
        for tag in cleaned.get("tags") or []:
            if tag.context_id != context.id:
                self.add_error("tags", f"Tag {tag.name} does not belong to the selected context.")
        return cleaned


class ApprovalActionForm(forms.Form):
    action = forms.ChoiceField(
        choices=[("approve", "Approve"), ("reject", "Reject"), ("needs_info", "Request info")]
    )
    reason = forms.CharField(required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("action") in ("reject", "needs_info") and not (cleaned.get("reason") or "").strip():
            self.add_error("reason", "A reason is required for this action.")
        return cleaned


class ExpenseActionForm(forms.Form):
    action = forms.ChoiceField(
        choices=[
            ("submit", "Submit"),
            ("discard", "Discard draft"),
            ("void", "Void"),
            ("resubmit", "Resubmit"),
        ]
    )
    reason = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("action") == "void" and not (cleaned.get("reason") or "").strip():
            self.add_error("reason", "A void reason is required.")
        return cleaned
