"""Bills and payment proof. Access rules: app/services/access.py (bill_access_filter).

System administrators are refused every endpoint here (403): reviewing readings does
not give them access to tenants' bills or payment proof.
"""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select

from app.core.clock import Now, as_utc, manila_today
from app.core.deps import DbSession, VerifiedUser, require_role
from app.models import AuditLog, Bill, BillingPeriod, BillStatus, PaymentProof, Role, Room, TenantAssignment, User
from app.schemas.bills import BillOut, PaymentProofLink, PaymentProofOut
from app.services import payment_proofs as proofs
from app.services.access import bill_access_filter, get_bill_for_user

router = APIRouter(prefix="/v1", tags=["bills"])

# Tenants and landlords only. ADMIN gets 403 from require_role.
BillUser = Depends(require_role(Role.TENANT, Role.LANDLORD))

PROOF_NOT_FOUND = "Payment proof not found"


def _bill_out(db: DbSession, bill: Bill) -> BillOut:
    period = db.get(BillingPeriod, bill.billing_period_id)
    assignment = db.get(TenantAssignment, bill.assignment_id)
    room = db.get(Room, assignment.room_id) if assignment else None
    assert period is not None and room is not None
    return BillOut(
        id=bill.bill_id,
        unit_id=room.room_id,
        unit_name=room.name,
        version=bill.version,
        status=bill.status.value,
        period_start=period.start_date,
        period_end=period.end_date,
        previous_reading_kwh=bill.previous_reading_kwh,
        current_reading_kwh=bill.current_reading_kwh,
        total_kwh=bill.total_kwh,
        rate_per_kwh=bill.rate_per_kwh,
        electricity_charge=bill.electricity_charge,
        total_amount=bill.total_amount,
        due_date=bill.due_date,
        sent_at=bill.sent_at,
    )


def _proof_out(proof: PaymentProof) -> PaymentProofOut:
    return PaymentProofOut(
        id=proof.proof_id,
        bill_id=proof.bill_id,
        content_type=proof.content_type,
        size_bytes=proof.size_bytes,
        uploaded_at=as_utc(proof.created_at),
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


# ---- Bills ---------------------------------------------------------------------------------


@router.get("/bills", response_model=list[BillOut])
def list_bills(db: DbSession, now: Now, user: User = BillUser) -> list[BillOut]:
    """Tenant: bills of their active tenancy (sent ones). Landlord: bills in their properties."""
    bills = db.scalars(
        select(Bill).where(bill_access_filter(user, manila_today(now))).order_by(Bill.created_at.desc())
    )
    return [_bill_out(db, b) for b in bills]


@router.get("/bills/{bill_id}", response_model=BillOut)
def get_bill(bill_id: uuid.UUID, db: DbSession, now: Now, user: User = BillUser) -> BillOut:
    return _bill_out(db, get_bill_for_user(db, user, bill_id, manila_today(now)))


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
    bill = get_bill_for_user(db, user, bill_id, manila_today(now))
    if bill.status != BillStatus.SENT:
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
        proofs.delete_quietly(key)  # no row points at it: don't leave the file behind
        raise
    return _proof_out(proof)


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
