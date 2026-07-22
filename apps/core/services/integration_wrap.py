"""Wrappers around third-party integrations."""

from __future__ import annotations

from decimal import Decimal

from apps.core.services.integration_http import IntegrationTimeout, run_with_timeout
from apps.core.services.payment_gateway import GatewayResult, PaymentGateway


class TimedPaymentGateway(PaymentGateway):
    """Wrap any payment gateway so payout/transfer/charge calls cannot hang workers."""

    def __init__(self, inner: PaymentGateway):
        self.inner = inner
        self.name = f"timed-{inner.name}"

    def create_customer(self, name: str, email: str) -> str:
        return run_with_timeout(self.inner.create_customer, name, email)

    def create_subscription(self, customer_ref: str, plan_code: str, trial_days: int = 0) -> GatewayResult:
        return run_with_timeout(self.inner.create_subscription, customer_ref, plan_code, trial_days)

    def cancel_subscription(self, subscription_ref: str) -> GatewayResult:
        return run_with_timeout(self.inner.cancel_subscription, subscription_ref)

    def charge(self, customer_ref: str, amount: Decimal, currency: str, description: str = "") -> GatewayResult:
        return run_with_timeout(self.inner.charge, customer_ref, amount, currency, description)

    def transfer(
        self, from_ref: str, to_ref: str, amount: Decimal, currency: str, description: str = ""
    ) -> GatewayResult:
        return run_with_timeout(self.inner.transfer, from_ref, to_ref, amount, currency, description)

    def payout(self, destination_ref: str, amount: Decimal, currency: str, description: str = "") -> GatewayResult:
        return run_with_timeout(self.inner.payout, destination_ref, amount, currency, description)


def wrap_gateway(gateway: PaymentGateway) -> PaymentGateway:
    return TimedPaymentGateway(gateway)
