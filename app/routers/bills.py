"""Bills and payment proof. Access rules: app/services/access.py (bill_access_filter).

System administrators are refused every endpoint here (403): reviewing readings does
not give them access to tenants' bills or payment proof.
"""

import uuid
from typing import Literal, cast
from decimal import Decimal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.clock import Now, as_utc, manila_today
from app.core.deps import DbSession, VerifiedUser, require_role
from app.models import (
    AuditLog,
    Bill,
    BillingPeriod,
    BillStatus,
    PaymentAcknowledgment,
    PaymentProof,
    PaymentProofStatus,
    Property,
    Role,
    Room,
    TenantAssignment,
    User,
)
from app.schemas.bills import (
    BillOut,
    PaymentAcknowledgmentOut,
    PaymentProofApprovalIn,
    PaymentProofLink,
    PaymentProofOut,
    BillOut,
    BillOverheadOut,
    BillRevisionIn,
    PaymentProofDecisionIn,
    PaymentProofLink,
    PaymentProofOut,
    ReceiptOut,
)
from app.services import payment_acknowledgments, payment_proofs as proofs
from app.services.access import bill_access_filter, get_bill_for_user
from app.services.landlord_billing import bill_export, bill_issuing, bill_revision, overdue
from app.services.landlord_billing import payment_proofs as proofs

router = APIRouter(prefix="/v1", tags=["bills"])

# Tenants and landlords only. ADMIN gets 403 from require_role.
BillUser = Depends(require_role(Role.TENANT, Role.LANDLORD))

PROOF_NOT_FOUND = "Payment proof not found"
ACKNOWLEDGMENT_NOT_FOUND = "Payment acknowledgment not found"


def _bill_out(db: DbSession, bill: Bill) -> BillOut:
    period = db.get(BillingPeriod, bill.billing_period_id)
    assignment = db.get(TenantAssignment, bill.assignment_id)
    room = db.get(Room, assignment.room_id) if assignment else None
    assert period is not None and assignment is not None and room is not None
    latest_version = db.scalar(
        select(func.max(Bill.version)).where(
            Bill.assignment_id == bill.assignment_id,
            Bill.billing_period_id == bill.billing_period_id,
        )
    )
    return BillOut(
        id=bill.bill_id,
        unit_id=room.room_id,
        unit_name=room.name,
        version=bill.version,
        status=bill.status.value,
        period_start=max(period.start_date, assignment.start_date),
        period_end=bill.period_end or period.end_date,  # earlier if billed before the cutoff
        previous_reading_kwh=bill.previous_reading_kwh,
        current_reading_kwh=bill.current_reading_kwh,
        total_kwh=bill.total_kwh,
        rate_per_kwh=bill.rate_per_kwh,
        electricity_charge=bill.electricity_charge,
        total_amount=bill.total_amount,
        due_date=bill.due_date,
        sent_at=bill.sent_at,
        provider_rate_per_kwh=bill.provider_rate_per_kwh,
        overheads=[
            BillOverheadOut(reason=o.reason, amount_per_kwh=o.amount_per_kwh)
            for o in bill_issuing.overheads_of(db, bill.bill_id)
        ],
        revises_bill_id=bill.revises_bill_id,
        is_latest_version=bill.version == latest_version,
    )


def _proof_out(proof: PaymentProof) -> PaymentProofOut:
    return PaymentProofOut(
        id=proof.proof_id,
        bill_id=proof.bill_id,
        status=proof.status,
        content_type=proof.content_type,
        size_bytes=proof.size_bytes,
        uploaded_at=as_utc(proof.created_at),
        review_status=cast(Literal["SUBMITTED", "APPROVED", "REJECTED"], proof.review_status),
        rejection_note=proof.rejection_note,
        reviewed_at=as_utc(proof.reviewed_at) if proof.reviewed_at else None,
    )


def _get_proof_for_user(db: DbSession, user: User, proof_id: uuid.UUID, now) -> PaymentProof:
    """The proof, if its bill is one this user may see (404 otherwise, same as a missing id)."""
    proof = db.scalar(
        select(PaymentProof)
        .join(Bill, Bill.bill_id == PaymentProof.bill_id)
        .where(PaymentProof.proof_id == proof_id, bill_access_filter(user, manila_today(now)))
    )
    if proof is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, PROOF_NOT_FOUND)
    return proof


def _audit(db: DbSession, user: User, action: str, proof: PaymentProof) -> None:
    db.add(
        AuditLog(
            user_id=user.user_id,
            action=action,
            entity_type="payment_proof",
            entity_id=proof.proof_id,
            new_value={"bill_id": str(proof.bill_id)},
        )
    )


def _acknowledgment_out(acknowledgment: PaymentAcknowledgment) -> PaymentAcknowledgmentOut:
    return PaymentAcknowledgmentOut(
        id=acknowledgment.acknowledgment_id,
        bill_id=acknowledgment.bill_id,
        amount=acknowledgment.amount,
        payment_date=acknowledgment.payment_date,
        payer_name=acknowledgment.payer_name,
        payee_name=acknowledgment.payee_name,
        issued_at=as_utc(acknowledgment.issued_at),
    )


def _review_audit(db: DbSession, user: User, action: str, proof: PaymentProof) -> None:
    db.add(
        AuditLog(
            user_id=user.user_id,
            action=action,
            entity_type="payment_proof",
            entity_id=proof.proof_id,
            old_value={"status": PaymentProofStatus.PENDING.value},
            new_value={"bill_id": str(proof.bill_id), "status": proof.status.value},
        )
    )


# ---- Bills ---------------------------------------------------------------------------------


@router.get("/bills", response_model=list[BillOut])
def list_bills(db: DbSession, now: Now, user: User = BillUser) -> list[BillOut]:
    """Tenant: bills of their active tenancy (sent ones). Landlord: bills in their properties."""
    scope = bill_access_filter(user, manila_today(now))
    if overdue.overdue_before(manila_today(now)) is not None:
        overdue.transition(db, manila_today(now), scope)
        db.commit()
    bills = db.scalars(
        select(Bill).where(scope).order_by(Bill.created_at.desc())
    )
    return [_bill_out(db, b) for b in bills]


@router.get("/bills/{bill_id}", response_model=BillOut)
def get_bill(bill_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> BillOut:
    bill = get_bill_for_user(db, user, bill_id, manila_today(now))
    if bill.status == BillStatus.SENT and overdue.unpaid_status(bill, manila_today(now)) == BillStatus.OVERDUE:
        overdue.transition(db, manila_today(now), Bill.bill_id == bill_id)
        db.commit()
    return _bill_out(db, bill)


@router.get("/bills/{bill_id}/receipt", response_model=ReceiptOut)
def bill_receipt(bill_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> ReceiptOut:
    """Acknowledge the exact version and amount confirmed by the landlord."""
    bill = get_bill_for_user(db, user, bill_id, manila_today(now))
    proof = db.scalar(select(PaymentProof).where(
        PaymentProof.bill_id == bill_id, PaymentProof.review_status == "APPROVED",
    ))
    if bill.status != BillStatus.PAID or bill.total_amount is None or not proof or not proof.reviewed_at or not proof.reviewed_by:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No payment acknowledgment available")
    payer = db.get(User, proof.uploaded_by)
    payee = db.get(User, proof.reviewed_by)
    assert payer and payee
    return ReceiptOut(
        receipt_number=f"ACK-{proof.proof_id.hex.upper()}",
        bill_id=bill_id,
        amount=bill.total_amount,
        payment_date=manila_today(proof.reviewed_at),
        payer_name=payer.display_name,
        payee_name=payee.display_name,
        issued_at=as_utc(proof.reviewed_at),
        disclaimer="Payment acknowledgment only. The date is the landlord's confirmation date. "
                   "This is not a BIR official receipt or invoice.",
    )


@router.post("/bills/{bill_id}/revisions", response_model=BillOut, status_code=status.HTTP_201_CREATED)
def create_bill_revision(
    bill_id: uuid.UUID,
    body: BillRevisionIn,
    db: DbSession,
    now: Now,
    user: User = Depends(require_role(Role.LANDLORD)),
) -> BillOut:
    original = get_bill_for_user(db, user, bill_id, manila_today(now))
    revised = bill_revision.revise_bill(db, original, body, user, now)
    db.commit()
    return _bill_out(db, revised)


@router.get("/bills/{bill_id}/export")
def export_bill(bill_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> Response:
    """Download the exact finalized bill version named by ``bill_id``."""
    bill = get_bill_for_user(db, user, bill_id, manila_today(now))
    if bill.status in (BillStatus.DRAFT, BillStatus.PENDING_READING, BillStatus.SUPERSEDED):
        raise HTTPException(status.HTTP_409_CONFLICT, "Only finalized bills can be exported")
    filename = f"eleconsulit-{bill_id}-v{bill.version}.pdf"
    return Response(
        bill_export.render_bill_pdf(db, bill),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---- Payment proof -----------------------------------------------------------------------


@router.post(
    "/bills/{bill_id}/payment-proofs",
    response_model=PaymentProofOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_payment_proof(
    bill_id: uuid.UUID,
    db: DbSession,
    now: Now,
    file: UploadFile = File(...),
    user: User = Depends(require_role(Role.TENANT)),
) -> PaymentProofOut:
    """The tenant uploads a photo or PDF of their payment for a sent bill."""
    get_bill_for_user(db, user, bill_id, manila_today(now))
    _require_latest(db, bill)
    bill = db.scalar(select(Bill).where(Bill.bill_id == bill_id).with_for_update())
    if bill is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bill not found")
    if bill.status not in (BillStatus.SENT, BillStatus.REVISED, BillStatus.OVERDUE):
        raise HTTPException(status.HTTP_409_CONFLICT, "Payment proof can only be added to an unpaid bill")
    count = db.scalar(select(func.count()).select_from(PaymentProof).where(PaymentProof.bill_id == bill_id))
    if (count or 0) >= proofs.MAX_PROOFS_PER_BILL:
        raise HTTPException(status.HTTP_409_CONFLICT, "This bill already has 5 payment proofs")

    data, kind = await proofs.read_upload(file)
    key = proofs.save(data, kind)
    proof = PaymentProof(
        proof_id=uuid.uuid4(),
        bill_id=bill.bill_id,
        uploaded_by=user.user_id,
        storage_key=key,
        content_type=kind.content_type,
        size_bytes=len(data),
        created_at=now,
    )
    db.add(proof)
    _audit(db, user, "payment_proof.uploaded", proof)
    try:
        db.commit()
    except Exception:
        db.rollback()
        proofs.delete_quietly(key)
        raise
    return _proof_out(proof)


def _require_latest(db: DbSession, bill: Bill) -> None:
    latest_version = db.scalar(select(func.max(Bill.version)).where(
        Bill.assignment_id == bill.assignment_id,
        Bill.billing_period_id == bill.billing_period_id,
    ))
    if bill.version != latest_version:
        raise HTTPException(status.HTTP_409_CONFLICT, "Use the latest bill version for payment proof")


@router.get("/bills/{bill_id}/payment-proofs", response_model=list[PaymentProofOut])
def list_payment_proofs(bill_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> list[PaymentProofOut]:
    get_bill_for_user(db, user, bill_id, manila_today(now))  # 404 if not theirs
    rows = db.scalars(
        select(PaymentProof).where(PaymentProof.bill_id == bill_id).order_by(PaymentProof.created_at)
    )
    return [_proof_out(p) for p in rows]


@router.post("/payment-proofs/{proof_id}/link", response_model=PaymentProofLink)
def payment_proof_link(proof_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> PaymentProofLink:
    """A private link to the file, valid for 5 minutes and only for this user."""
    proof = _get_proof_for_user(db, user, proof_id, now)
    token, expires_at = proofs.make_link_token(proof.proof_id, user.user_id, now)
    _audit(db, user, "payment_proof.link_issued", proof)
    db.commit()
    return PaymentProofLink(url=f"/v1/payment-proofs/{proof_id}/file?token={token}", expires_at=expires_at)


@router.post("/payment-proofs/{proof_id}/decision", response_model=BillOut)
def decide_payment_proof(
    proof_id: uuid.UUID,
    body: PaymentProofDecisionIn,
    db: DbSession,
    now: Now,
    user: User = Depends(require_role(Role.LANDLORD)),
) -> BillOut:
    proof = _get_proof_for_user(db, user, proof_id, now)
    bill = db.get(Bill, proof.bill_id, with_for_update=True, populate_existing=True)
    assert bill is not None
    _require_latest(db, bill)
    db.refresh(proof)
    if proof.review_status != "SUBMITTED":
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment proof has already been reviewed")
    previous_status = bill.status.value
    if bill.status not in (BillStatus.SENT, BillStatus.REVISED, BillStatus.OVERDUE):
        raise HTTPException(status.HTTP_409_CONFLICT, "This bill is no longer awaiting payment review")

    approved = body.decision == "APPROVE"
    proof.review_status = "APPROVED" if approved else "REJECTED"
    proof.rejection_note = None if approved else body.note
    proof.reviewed_by = user.user_id
    proof.reviewed_at = now
    bill.status = BillStatus.PAID if approved else overdue.unpaid_status(bill, manila_today(now))
    db.add(
        AuditLog(
            user_id=user.user_id,
            action="payment_proof.approved" if approved else "payment_proof.rejected",
            entity_type="payment_proof",
            entity_id=proof.proof_id,
            old_value={"review_status": "SUBMITTED", "bill_status": previous_status},
            new_value={"review_status": proof.review_status, "bill_status": bill.status.value},
            reason=body.note,
        )
    )
    db.commit()
    return _bill_out(db, bill)


@router.get("/payment-proofs/{proof_id}/file", response_class=FileResponse)
def payment_proof_file(
    proof_id: uuid.UUID, db: DbSession, now: Now, token: str = Query(max_length=2000)
) -> FileResponse:
    """Downloads the file with a link from POST /link. No Authorization header needed, but
    the user the link was made for must still be allowed to see the bill right now."""
    user_id = proofs.read_link_token(token, proof_id, now)
    user = db.get(User, user_id) if user_id else None
    if (
        user is None
        or not user.is_active
        or user.email_verified_at is None
        or user.role not in (Role.TENANT, Role.LANDLORD)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, PROOF_NOT_FOUND)
    proof = _get_proof_for_user(db, user, proof_id, now)
    path = proofs.path_of(proof.storage_key)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, PROOF_NOT_FOUND)
    return FileResponse(
        path,
        media_type=proof.content_type,
        filename=f"payment-proof{path.suffix}",
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post(
    "/payment-proofs/{proof_id}/approve",
    response_model=PaymentAcknowledgmentOut,
)
def approve_payment_proof(
    proof_id: uuid.UUID,
    body: PaymentProofApprovalIn,
    db: DbSession,
    now: Now,
    user: User = Depends(require_role(Role.LANDLORD)),
) -> PaymentAcknowledgmentOut:
    """Approve a submitted proof, mark its bill paid, and issue one stable acknowledgment."""
    _get_proof_for_user(db, user, proof_id, now)
    proof = db.scalar(
        select(PaymentProof).where(PaymentProof.proof_id == proof_id).with_for_update()
    )
    if proof is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, PROOF_NOT_FOUND)

    bill = db.scalar(select(Bill).where(Bill.bill_id == proof.bill_id).with_for_update())
    if bill is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bill not found")

    if bill.status == BillStatus.PAID:
        existing = db.scalar(
            select(PaymentAcknowledgment).where(PaymentAcknowledgment.bill_id == bill.bill_id)
        )
        if existing is not None and existing.proof_id == proof.proof_id:
            return _acknowledgment_out(existing)
        raise HTTPException(status.HTTP_409_CONFLICT, "This bill has already been paid")
    if bill.status != BillStatus.SENT:
        raise HTTPException(status.HTTP_409_CONFLICT, "Payment proof can only be approved for an unpaid bill")
    if proof.status != PaymentProofStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment proof has already been reviewed")

    assignment = db.get(TenantAssignment, bill.assignment_id)
    room = db.get(Room, assignment.room_id) if assignment is not None else None
    property_ = db.get(Property, room.property_id) if room is not None else None
    payer = db.get(User, assignment.tenant_id) if assignment is not None else None
    payee = db.get(User, property_.landlord_id) if property_ is not None else None
    if payer is None or payee is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The bill payer or payee could not be determined")

    issued_at = as_utc(now)
    proof.status = PaymentProofStatus.APPROVED
    proof.reviewed_by = user.user_id
    proof.reviewed_at = issued_at
    proof.payment_date = body.payment_date
    bill.status = BillStatus.PAID
    acknowledgment = PaymentAcknowledgment(
        acknowledgment_id=uuid.uuid4(),
        bill_id=bill.bill_id,
        proof_id=proof.proof_id,
        amount=Decimal(bill.total_amount),
        payment_date=body.payment_date,
        payer_name=payer.display_name,
        payee_name=payee.display_name,
        issued_at=issued_at,
        disclaimer=payment_acknowledgments.DISCLAIMER,
    )
    db.add(acknowledgment)
    _review_audit(db, user, "payment_proof.approved", proof)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(PaymentAcknowledgment).where(PaymentAcknowledgment.bill_id == bill.bill_id)
        )
        if existing is not None and existing.proof_id == proof.proof_id:
            return _acknowledgment_out(existing)
        if existing is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "This bill has already been paid")
        raise
    return _acknowledgment_out(acknowledgment)


@router.post(
    "/payment-proofs/{proof_id}/reject",
    status_code=status.HTTP_204_NO_CONTENT,
)
def reject_payment_proof(
    proof_id: uuid.UUID,
    db: DbSession,
    now: Now,
    user: User = Depends(require_role(Role.LANDLORD)),
) -> Response:
    """Reject a submitted proof. A rejected proof never issues an acknowledgment."""
    _get_proof_for_user(db, user, proof_id, now)
    proof = db.scalar(
        select(PaymentProof).where(PaymentProof.proof_id == proof_id).with_for_update()
    )
    if proof is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, PROOF_NOT_FOUND)
    bill = db.scalar(select(Bill).where(Bill.bill_id == proof.bill_id).with_for_update())
    if bill is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bill not found")

    if proof.status == PaymentProofStatus.REJECTED:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    if bill.status != BillStatus.SENT or proof.status != PaymentProofStatus.PENDING:
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment proof can no longer be rejected")

    proof.status = PaymentProofStatus.REJECTED
    proof.reviewed_by = user.user_id
    proof.reviewed_at = as_utc(now)
    _review_audit(db, user, "payment_proof.rejected", proof)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/bills/{bill_id}/acknowledgment", response_class=Response)
def download_payment_acknowledgment(
    bill_id: uuid.UUID,
    db: DbSession,
    now: Now,
    user: User = Depends(require_role(Role.TENANT)),
) -> Response:
    """Download the acknowledgment snapshot for the tenant's approved payment."""
    bill = get_bill_for_user(db, user, bill_id, manila_today(now))
    acknowledgment = db.scalar(
        select(PaymentAcknowledgment).where(PaymentAcknowledgment.bill_id == bill.bill_id)
    )
    if bill.status != BillStatus.PAID or acknowledgment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, ACKNOWLEDGMENT_NOT_FOUND)
    return Response(
        content=payment_acknowledgments.render(acknowledgment),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="payment-acknowledgment-{bill.bill_id}.pdf"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
