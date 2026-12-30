from sqlalchemy import select

from app.devtools.seed import _demo_property
from app.models import Bill, BillStatus, Role
from tests.conftest import auth_header, make_user


def test_demo_seed_creates_one_repeatable_sent_bill(db, client):
    landlord = make_user(db, "seed.landlord@test.local", Role.LANDLORD)
    tenant = make_user(db, "seed.tenant@test.local", Role.TENANT)

    _demo_property(db, landlord, tenant)
    db.commit()
    first = db.scalar(select(Bill))
    assert first is not None
    assert first.status == BillStatus.SENT
    response = client.get("/v1/bills", headers=auth_header(client, "seed.tenant@test.local"))
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(first.bill_id)]

    _demo_property(db, landlord, tenant)
    db.commit()
    bills = list(db.scalars(select(Bill)))
    assert len(bills) == 1
    assert bills[0].bill_id == first.bill_id
