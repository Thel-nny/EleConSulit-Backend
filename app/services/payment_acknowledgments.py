"""Stable PDF downloads for issued non-BIR payment acknowledgments."""

from io import BytesIO
from xml.sax.saxutils import escape

from app.core.clock import MANILA, as_utc
from app.models import PaymentAcknowledgment
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph
from reportlab.pdfgen import canvas

DISCLAIMER = "This is a non-BIR acknowledgment of payment. It is not an official BIR receipt or invoice."

_NAVY = colors.HexColor("#18324F")
_TEAL = colors.HexColor("#2A8C82")
_INK = colors.HexColor("#263746")
_MUTED = colors.HexColor("#657789")
_PANEL = colors.HexColor("#F2F6F9")
_RULE = colors.HexColor("#DCE4EA")


def render(acknowledgment: PaymentAcknowledgment) -> bytes:
    """Render the stored acknowledgment snapshot as a styled, single-page PDF."""
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=letter, pageCompression=0, invariant=1)
    page_width, page_height = letter
    margin = 52
    content_width = page_width - margin * 2

    pdf.setTitle(f"Payment acknowledgment - {acknowledgment.bill_id}")
    pdf.setSubject("Non-BIR acknowledgment of payment")

    header_height = 126
    pdf.setFillColor(_NAVY)
    pdf.rect(0, page_height - header_height, page_width, header_height, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(margin, page_height - 34, "ELECONSULIT  /  PAYMENT RECORD")
    pdf.setFont("Helvetica-Bold", 22)
    pdf.drawString(margin, page_height - 70, "Payment acknowledgment")
    pdf.setFillColor(colors.HexColor("#C9D7E3"))
    pdf.setFont("Helvetica", 9)
    pdf.drawString(margin, page_height - 91, "Confirmation of payment received for the bill below")
    pdf.setFillColor(colors.HexColor("#D7EFEA"))
    pdf.roundRect(page_width - margin - 112, page_height - 109, 112, 23, 11, fill=1, stroke=0)
    pdf.setFillColor(_TEAL)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawCentredString(page_width - margin - 56, page_height - 101, "NON-BIR DOCUMENT")

    card_top = page_height - header_height - 20
    card_height = 88
    card_bottom = card_top - card_height
    pdf.setFillColor(_PANEL)
    pdf.roundRect(margin, card_bottom, content_width, card_height, 9, fill=1, stroke=0)
    pdf.setFillColor(_MUTED)
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawString(margin + 18, card_top - 23, "AMOUNT RECEIVED")
    pdf.setFillColor(_NAVY)
    pdf.setFont("Helvetica-Bold", 25)
    pdf.drawString(margin + 18, card_bottom + 20, f"PHP {acknowledgment.amount:,.2f}")
    pdf.setFillColor(_TEAL)
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawRightString(page_width - margin - 18, card_bottom + 23, "PAYMENT CONFIRMED")

    y = card_bottom - 34
    pdf.setFillColor(_NAVY)
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin, y, "PAYMENT DETAILS")
    y -= 14
    pdf.setStrokeColor(_RULE)
    pdf.setLineWidth(0.8)
    pdf.line(margin, y, page_width - margin, y)
    y -= 18

    issued_at = as_utc(acknowledgment.issued_at).astimezone(MANILA)
    issued_time = (
        f"{issued_at:%B} {issued_at.day}, {issued_at.year} at "
        f"{issued_at.hour % 12 or 12}:{issued_at.minute:02d} "
        f"{'AM' if issued_at.hour < 12 else 'PM'} PHT"
    )
    fields = (
        ("Bill ID", str(acknowledgment.bill_id)),
        ("Payment date", acknowledgment.payment_date.isoformat()),
        ("Payer", acknowledgment.payer_name),
        ("Payee", acknowledgment.payee_name),
        ("Issued at (PHT)", issued_time),
    )
    label_width = 118
    value_style = ParagraphStyle(
        "AcknowledgmentValue",
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=_INK,
        splitLongWords=True,
    )
    for label, value in fields:
        pdf.setFillColor(_MUTED)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(margin, y, label.upper())
        paragraph = Paragraph(escape(value), value_style)
        _, paragraph_height = paragraph.wrap(content_width - label_width, page_height)
        paragraph.drawOn(pdf, margin + label_width, y - paragraph_height + 3)
        y -= max(25, paragraph_height + 12)
        pdf.setStrokeColor(_RULE)
        pdf.line(margin, y, page_width - margin, y)
        y -= 16

    disclaimer_style = ParagraphStyle(
        "AcknowledgmentDisclaimer",
        fontName="Helvetica",
        fontSize=9,
        leading=13,
        textColor=_INK,
        splitLongWords=True,
    )
    disclaimer = Paragraph(escape(acknowledgment.disclaimer), disclaimer_style)
    _, disclaimer_height = disclaimer.wrap(content_width - 36, page_height)
    disclaimer_box_height = disclaimer_height + 42
    disclaimer_bottom = max(margin, y - disclaimer_box_height - 22)
    disclaimer_top = disclaimer_bottom + disclaimer_box_height
    pdf.setFillColor(colors.HexColor("#FFF8E8"))
    pdf.roundRect(
        margin,
        disclaimer_bottom,
        content_width,
        disclaimer_box_height,
        8,
        fill=1,
        stroke=0,
    )
    pdf.setFillColor(colors.HexColor("#8A641D"))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(margin + 18, disclaimer_top - 22, "IMPORTANT")
    disclaimer.drawOn(pdf, margin + 18, disclaimer_top - 32 - disclaimer_height)

    pdf.save()
    return output.getvalue()
