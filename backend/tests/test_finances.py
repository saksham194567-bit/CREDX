from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base
from app.models import Customer, Transaction
from app.schemas import CustomerIn, TransactionIn


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


def make_customer(db):
    customer = Customer(**CustomerIn(name="Rahul", mobile_number="+919876543210").model_dump())
    db.add(customer); db.commit(); db.refresh(customer)
    return customer


def payload(customer_id, kind, amount, key):
    return TransactionIn(customer_id=customer_id, transaction_type=kind, amount=Decimal(amount), reason="Personal requirement", transaction_date=date(2026, 12, 3), idempotency_key=key)


def test_decimal_totals_and_credit_confirmation(db):
    customer = make_customer(db)
    result = main.create_transaction(payload(customer.id, "given", "100.10", "request-given-0001"), db)
    assert Decimal(result["amount"]) == Decimal("100.10")
    with pytest.raises(HTTPException) as exc:
        main.create_transaction(payload(customer.id, "received", "120.25", "request-received1"), db)
    assert exc.value.status_code == 409
    received = payload(customer.id, "received", "120.25", "request-received1").model_copy(update={"allow_credit": True})
    main.create_transaction(received, db)
    assert main.balances(db, customer.id)["balance"] == Decimal("-20.15")


def test_idempotency_and_linked_reversal(db):
    customer = make_customer(db)
    data = payload(customer.id, "given", "50.00", "request-reverse-01")
    first = main.create_transaction(data, db)
    again = main.create_transaction(data, db)
    assert first["id"] == again["id"]
    correction = main.reverse_transaction(first["id"], {"reason": "Entered incorrectly"}, db)
    assert correction["status"] == "reversed"
    assert main.balances(db, customer.id)["balance"] == Decimal("0.00")
    with pytest.raises(HTTPException) as exc:
        main.reverse_transaction(first["id"], {"reason": "Again"}, db)
    assert exc.value.status_code == 409


def test_weekly_totals_and_pending_age_groups(db):
    customer = make_customer(db)
    db.add(Transaction(customer_id=customer.id, mobile_snapshot=customer.mobile_number, transaction_type="given", amount=Decimal("75.00"), reason="Test", transaction_date=date(2026, 12, 1)))
    db.add(Transaction(customer_id=customer.id, mobile_snapshot=customer.mobile_number, transaction_type="received", amount=Decimal("25.00"), reason="Test", transaction_date=date(2026, 12, 2)))
    db.commit()
    report = main.weekly_data(db, date(2026, 11, 30), date(2026, 12, 6))
    assert report["total_given"] == Decimal("75.00")
    assert report["total_received"] == Decimal("25.00")
    assert report["net_cash_movement"] == Decimal("-50.00")
    pending = main.pending_customers(db)
    assert pending[0]["balance"] == Decimal("50.00")
    assert pending[0]["age_category"] in {"0–7 days", "8–30 days", "31–60 days", "More than 60 days"}


def test_archive_preserves_history_and_pending_balance(db):
    customer = make_customer(db)
    main.create_transaction(payload(customer.id, "given", "80.00", "request-archive-01"), db)
    assert main.archive_customer(customer.id, db)["status"] == "archived"
    assert main.get_customer(customer.id, db)["transactions"][0]["amount"] == Decimal("80.00")
    assert main.pending_customers(db)[0]["balance"] == Decimal("80.00")
