"""Render an immutable bill snapshot as a portable PDF."""

from io import BytesIO
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Bill, BillingPeriod, MeterReading, Room, TenantAssignment

from .bill_issuing import overheads_of


def _money(value) -> str:
    return f"PHP {value:,.2f}"


def _rate(value) -> str:
    # Preserve stored precision on older bills and overheads.
    return _money(value) if value == round(value, 2) else f"PHP {value:,.4f}"


def _reading_image(reading: MeterReading | None) -> Path | None:
    if reading is None or not reading.image_path:
        return None
    candidate = Path(reading.image_path)
    if not candidate.is_absolute():
        candidate = Path(settings.upload_dir) / candidate
    candidate = candidate.resolve()
    upload_root = Path(settings.upload_dir).resolve()
    if candidate != upload_root and upload_root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


def render_bill_pdf(db: Session, bill: Bill) -> bytes:
    """Build the exact requested version; callers must authorize ``bill`` first."""
    period = db.get(BillingPeriod, bill.billing_period_id)
    assignment = db.get(TenantAssignment, bill.assignment_id)
    room = db.get(Room, assignment.room_id) if assignment else None
    assert period is not None
    assert assignment is not None
    assert room is not None

    previous = db.get(MeterReading, bill.previous_reading_id) if bill.previous_reading_id else None
    current = db.get(MeterReading, bill.current_reading_id)
    overheads = overheads_of(db, bill.bill_id)
    start = max(period.start_date, assignment.start_date)
    end = bill.period_end or period.end_date

    out = BytesIO()
    doc = SimpleDocTemplate(
        out,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"EleConSulit bill {bill.bill_id} version {bill.version}",
        author="EleConSulit",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="Right", parent=styles["BodyText"], alignment=TA_RIGHT))
    story = [
        Paragraph("EleConSulit", styles["Title"]),
        Paragraph(f"Finalized electric bill - Version {bill.version}", styles["Heading2"]),
        Spacer(1, 3 * mm),
        Table(
            [
                ["Bill ID", str(bill.bill_id)],
                ["Room", room.name],
                ["Billing period", f"{start:%b %d, %Y} - {end:%b %d, %Y}"],
                ["Due date", bill.due_date.strftime("%b %d, %Y") if bill.due_date else "Not set"],
                ["Status", bill.status.value],
            ],
            colWidths=[42 * mm, 125 * mm],
            style=[("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#50646A")), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)],
        ),
        Spacer(1, 5 * mm),
        Paragraph("Reading and charge details", styles["Heading2"]),
        Table(
            [
                ["Previous reading", f"{bill.previous_reading_kwh:,.3f} kWh"],
                ["Current reading", f"{bill.current_reading_kwh:,.3f} kWh"],
                ["Consumption", f"{bill.total_kwh:,.3f} kWh"],
                ["Rate", f"{_rate(bill.rate_per_kwh)} / kWh"],
                ["Electricity charge", _money(bill.electricity_charge)],
            ],
            colWidths=[100 * mm, 67 * mm],
            style=[
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D9E4E6")),
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F3F8F8")),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("PADDING", (0, 0), (-1, -1), 8),
            ],
        ),
        Spacer(1, 5 * mm),
        Paragraph("Overhead items", styles["Heading2"]),
    ]
    overhead_rows = [["Reason", "Amount per kWh"]]
    overhead_rows.extend(
        [[item.reason, _rate(item.amount_per_kwh) if item.amount_per_kwh is not None else "Included in rate"] for item in overheads]
    )
    if not overheads:
        overhead_rows.append(["No overhead items", "-"])
    story.extend(
        [
            Table(
                overhead_rows,
                colWidths=[112 * mm, 55 * mm],
                style=[
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0C6B67")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#D9E4E6")),
                    ("ALIGN", (1, 1), (1, -1), "RIGHT"),
                    ("PADDING", (0, 0), (-1, -1), 8),
                ],
            ),
            Spacer(1, 5 * mm),
            Table(
                [[Paragraph("TOTAL", styles["Heading3"]), Paragraph(_money(bill.total_amount), styles["Right"])]],
                colWidths=[100 * mm, 67 * mm],
                style=[("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E5F6F3")), ("PADDING", (0, 0), (-1, -1), 10)],
            ),
            Spacer(1, 7 * mm),
            Paragraph("Meter-photo evidence", styles["Heading2"]),
        ]
    )

    evidence = [("Previous reading", previous), ("Current reading", current)]
    for label, reading in evidence:
        path = _reading_image(reading)
        caption = label
        if reading is not None:
            caption += f" - captured {reading.captured_at:%b %d, %Y %H:%M}"
        block: list = [Paragraph(caption, styles["Heading3"])]
        if path:
            block.append(Image(str(path), width=150 * mm, height=78 * mm, kind="proportional"))
        else:
            block.append(Paragraph("Photo evidence was not captured for this reading.", styles["BodyText"]))
        block.append(Spacer(1, 4 * mm))
        story.append(KeepTogether(block))

    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#66777C"))
        canvas.drawString(18 * mm, 9 * mm, f"Bill {bill.bill_id} - version {bill.version}")
        canvas.drawRightString(192 * mm, 9 * mm, f"Page {document.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
