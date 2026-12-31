"""Stable PDF downloads for issued non-BIR payment acknowledgments."""

from io import BytesIO

from app.core.clock import as_utc
from app.models import PaymentAcknowledgment
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

DISCLAIMER = "This is a non-BIR acknowledgment of payment. It is not an official BIR receipt or invoice."


def render(acknowledgment: PaymentAcknowledgment) -> bytes:
    """Render the stored acknowledgment snapshot as a PDF document."""
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter, pageCompression=0, invariant=1)
    page_width, page_height = letter
    margin = 54
    content_width = page_width - margin * 2
    y = page_height - margin

    pdf.setTitle(f"Payment acknowledgment - {acknowledgment.bill_id}")
    pdf.setSubject("Non-BIR acknowledgment of payment")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(margin, y, "PAYMENT ACKNOWLEDGMENT")
    y -= 24
    pdf.setStrokeColorRGB(0.2, 0.35, 0.5)
    pdf.setLineWidth(1)
    pdf.line(margin, y, page_width - margin, y)
    y -= 30

    fields = (
        ("Bill ID", str(acknowledgment.bill_id)),
        ("Amount", f"PHP {acknowledgment.amount:.2f}"),
        ("Payment date", acknowledgment.payment_date.isoformat()),
        ("Payer", acknowledgment.payer_name),
        ("Payee", acknowledgment.payee_name),
        (
            "Issued at (UTC)",
            as_utc(acknowledgment.issued_at).isoformat().replace("+00:00", "Z"),
        ),
    )
    label_width = 112
    for label, value in fields:
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(margin, y, f"{label}:")
        pdf.setFont("Helvetica", 10)
        value_lines = simpleSplit(value, "Helvetica", 10, content_width - label_width)
        for index, line in enumerate(value_lines):
            pdf.drawString(margin + label_width, y - index * 14, line)
        y -= max(24, len(value_lines) * 14 + 10)

    y -= 8
    pdf.setStrokeColorRGB(0.75, 0.75, 0.75)
    pdf.line(margin, y, page_width - margin, y)
    y -= 24
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin, y, "Disclaimer")
    y -= 16
    pdf.setFont("Helvetica", 9)
    for line in simpleSplit(acknowledgment.disclaimer, "Helvetica", 9, content_width):
        pdf.drawString(margin, y, line)
        y -= 13

    pdf.save()
    return output.getvalue()
