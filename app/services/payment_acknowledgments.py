"""Stable text downloads for issued non-BIR payment acknowledgments."""

from app.core.clock import as_utc
from app.models import PaymentAcknowledgment

DISCLAIMER = "This is a non-BIR acknowledgment of payment. It is not an official BIR receipt or invoice."


def render(acknowledgment: PaymentAcknowledgment) -> bytes:
    """Render the stored acknowledgment snapshot as a UTF-8 text file."""
    lines = (
        "PAYMENT ACKNOWLEDGMENT",
        f"Bill ID: {acknowledgment.bill_id}",
        f"Amount: PHP {acknowledgment.amount:.2f}",
        f"Payment date: {acknowledgment.payment_date.isoformat()}",
        f"Payer: {acknowledgment.payer_name}",
        f"Payee: {acknowledgment.payee_name}",
        f"Issued at (UTC): {as_utc(acknowledgment.issued_at).isoformat().replace('+00:00', 'Z')}",
        "",
        acknowledgment.disclaimer,
        "",
    )
    return "\n".join(lines).encode("utf-8")
