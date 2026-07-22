"""Payment gateway adapter services."""

from __future__ import annotations

import secrets
from decimal import Decimal

from django.conf import settings
from django.utils.module_loading import import_string


class GatewayError(RuntimeError):
    pass


class GatewayResult:
    def __init__(self, ref: str, status: str, raw: dict | None = None):
        self.ref = ref
        self.status = status  # "succeeded" | "failed"
        self.raw = raw or {}

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


class PaymentGateway:
    """Interface for payment/payout providers. Swap the ``PAYMENT_GATEWAY``
    setting to a real implementation (e.g. Stripe) without touching callers."""

    name = "base"

    def create_customer(self, name: str, email: str) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    def create_subscription(
        self, customer_ref: str, plan_code: str, trial_days: int = 0
    ) -> GatewayResult:  # pragma: no cover
        raise NotImplementedError

    def cancel_subscription(self, subscription_ref: str) -> GatewayResult:  # pragma: no cover
        raise NotImplementedError

    def charge(
        self, customer_ref: str, amount: Decimal, currency: str, description: str = ""
    ) -> GatewayResult:  # pragma: no cover
        raise NotImplementedError

    def transfer(
        self, from_ref: str, to_ref: str, amount: Decimal, currency: str, description: str = ""
    ) -> GatewayResult:  # pragma: no cover
        raise NotImplementedError

    def payout(
        self, destination_ref: str, amount: Decimal, currency: str, description: str = ""
    ) -> GatewayResult:  # pragma: no cover
        raise NotImplementedError


class SimulatedGateway(PaymentGateway):
    """Deterministic in-process gateway for dev/CI. Always succeeds unless the
    amount is non-positive or the description contains ``FORCE_FAIL`` (so tests
    can exercise the failure path)."""

    name = "simulated"

    def _result(self, prefix: str, amount: Decimal, description: str) -> GatewayResult:
        if amount is not None and Decimal(amount) <= 0:
            return GatewayResult("", "failed", {"reason": "non_positive_amount"})
        if "FORCE_FAIL" in (description or ""):
            return GatewayResult("", "failed", {"reason": "forced"})
        return GatewayResult(f"{prefix}_{secrets.token_hex(8)}", "succeeded", {"description": description})

    def create_customer(self, name: str, email: str) -> str:
        return f"cus_{secrets.token_hex(8)}"

    def create_subscription(self, customer_ref: str, plan_code: str, trial_days: int = 0) -> GatewayResult:
        return GatewayResult(f"sub_{secrets.token_hex(8)}", "succeeded", {"plan": plan_code, "trial_days": trial_days})

    def cancel_subscription(self, subscription_ref: str) -> GatewayResult:
        return GatewayResult(subscription_ref, "succeeded", {"canceled": True})

    def charge(self, customer_ref: str, amount: Decimal, currency: str, description: str = "") -> GatewayResult:
        return self._result("ch", amount, description)

    def transfer(
        self, from_ref: str, to_ref: str, amount: Decimal, currency: str, description: str = ""
    ) -> GatewayResult:
        return self._result("tr", amount, description)

    def payout(self, destination_ref: str, amount: Decimal, currency: str, description: str = "") -> GatewayResult:
        return self._result("po", amount, description)


def get_payment_gateway() -> PaymentGateway:
    from apps.core.services.integration_wrap import wrap_gateway

    dotted = getattr(settings, "PAYMENT_GATEWAY", "apps.core.services.payment_gateway.SimulatedGateway")
    return wrap_gateway(import_string(dotted)())
