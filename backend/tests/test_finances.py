from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.database import Base
from app.models import Customer, Product, ProductVariety, Shop, Transaction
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


def test_public_bill_uses_server_price_and_is_idempotent(db):
    from app.models import UserAccount

    owner = UserAccount(username="shop-owner", display_name="Shop Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="Corner Shop", public_token="secure-test-shop-token-0123456789")
    db.add(shop); db.flush()
    product = Product(shop_id=shop.id, name="Rice")
    db.add(product); db.flush()
    variety = ProductVariety(product_id=product.id, public_id="rice-regular-test", label="Regular", unit="kg", price_paise=6500)
    db.add(variety); db.commit()

    payload = {"idempotency_key": "bill-request-test-0001", "items": [{"product_id": product.id,
        "variety_id": variety.id, "quantity": 2, "price_paise": 1}]}
    with pytest.raises(HTTPException) as invalid_phone:
        main.submit_public_bill(shop.public_token, {**payload,"idempotency_key":"bill-request-invalid-phone","customer_phone":"not-a-phone"}, db)
    assert invalid_phone.value.status_code == 422
    bill = main.submit_public_bill(shop.public_token, payload, db)
    duplicate = main.submit_public_bill(shop.public_token, payload, db)

    assert bill["total_paise"] == 13000
    assert bill["items"][0]["unit_price_paise"] == 6500
    assert bill["status"] == "PENDING_OWNER_APPROVAL"
    assert duplicate["bill_id"] == bill["bill_id"]
    cancelled = main.submit_public_bill(shop.public_token, {"idempotency_key":"bill-request-cancel-0001","items":[{"product_id":product.id,"variety_id":variety.id,"quantity":1}]}, db)
    assert main.cancel_public_bill(cancelled["bill_id"],db)["status"] == "CANCELLED"
    with pytest.raises(HTTPException) as cannot_cancel:
        main.cancel_public_bill(cancelled["bill_id"],db)
    assert cannot_cancel.value.status_code == 409


def test_shop_qr_download_returns_svg_for_owner(db, monkeypatch):
    from starlette.requests import Request
    from app.models import UserAccount

    owner = UserAccount(username="qr-owner", display_name="QR Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="QR Shop", public_token="secure-qr-shop-token-012345678")
    db.add(shop); db.commit()
    monkeypatch.setattr(main, "identity_user", lambda request, session: owner)
    scope = {"type": "http", "method": "GET", "path": f"/api/shops/{shop.id}/qr.svg", "headers": [],
        "query_string": b"", "server": ("test", 80), "client": ("test", 1234), "scheme": "http", "http_version": "1.1"}
    response = main.shop_qr_svg(shop.id, Request(scope), db)
    assert response.media_type == "image/svg+xml"
    assert b"<svg" in response.body


def test_approved_bill_payment_states_and_credit_repayment(db, monkeypatch):
    from starlette.requests import Request
    from app.models import CreditLedgerEntry, UserAccount

    owner = UserAccount(username="payment-owner", display_name="Payment Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="Pay Shop", public_token="secure-payment-shop-token-01234567", upi_id="shop@upi")
    db.add(shop); db.flush()
    bill_upi = main.Bill(shop_id=shop.id, public_id="customer-bill-capability-upi-123456", idempotency_key="payment-test-bill-upi-0001", status="APPROVED", subtotal_paise=10000, total_paise=10000)
    bill_reject = main.Bill(shop_id=shop.id, public_id="customer-bill-capability-reject-123456", idempotency_key="payment-test-bill-reject-0001", status="APPROVED", subtotal_paise=10000, total_paise=10000)
    bill_cash = main.Bill(shop_id=shop.id, public_id="customer-bill-capability-cash-123456", idempotency_key="payment-test-bill-cash-0001", status="APPROVED", subtotal_paise=10000, total_paise=10000)
    bill_credit = main.Bill(shop_id=shop.id, public_id="customer-bill-capability-credit-1234", idempotency_key="payment-test-bill-credit-001", status="APPROVED", customer_name="Asha", customer_phone="+919876543210", subtotal_paise=10000, total_paise=10000)
    db.add_all([bill_upi,bill_reject,bill_cash,bill_credit]); db.commit()

    upi = main.choose_bill_payment(bill_upi.public_id, {"method":"UPI","idempotency_key":"payment-upi-request-01"}, db)
    assert upi["status"] == "PENDING_VERIFICATION"
    assert upi["amount_paise"] == 10000
    upi_retry = main.choose_bill_payment(bill_upi.public_id, {"method":"UPI","idempotency_key":"payment-upi-request-02"}, db)
    assert upi_retry["id"] == upi["id"]
    with pytest.raises(HTTPException): main.choose_bill_payment(bill_upi.public_id, {"method":"CASH","cash_received_paise":10000,"idempotency_key":"payment-cash-conflict-01"}, db)
    cash = main.choose_bill_payment(bill_cash.public_id, {"method":"CASH","cash_received_paise":5000,"idempotency_key":"payment-cash-request1"}, db)
    assert cash["status"] == "PENDING_OWNER_CONFIRMATION"
    assert cash["received_paise"] == 5000
    monkeypatch.setattr(main, "identity_user", lambda request, session: owner)
    monkeypatch.setattr(main, "check_identity_request", lambda request: None)
    scope = {"type":"http","method":"POST","path":f"/api/shops/{shop.id}/payments/decision","headers":[],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    request = Request(scope)
    rejected_upi = main.choose_bill_payment(bill_reject.public_id,{"method":"UPI","idempotency_key":"payment-upi-reject-0001"},db)
    with pytest.raises(HTTPException) as missing_reason:
        main.decide_payment(shop.id,rejected_upi["id"],{"decision":"reject"},request,db)
    assert missing_reason.value.status_code == 422
    rejected = main.decide_payment(shop.id,rejected_upi["id"],{"decision":"reject","note":"Reference did not match"},request,db)
    assert rejected["decision_note"] == "Reference did not match"
    cash_row = db.query(main.PaymentTransaction).filter_by(bill_id=bill_cash.id, idempotency_key="payment-cash-request1").one()
    assert main.decide_payment(shop.id,cash_row.id,{"decision":"confirm_cash"},request,db)["status"] == "PARTIALLY_PAID"
    assert main.bill_public_dict(db,bill_cash)["remaining_paise"] == 5000
    topup = main.choose_bill_payment(bill_cash.public_id,{"method":"CASH","cash_received_paise":7000,"idempotency_key":"payment-cash-topup-0001"},db)
    assert topup["amount_paise"] == 5000
    assert topup["change_paise"] == 2000
    topup_row = db.query(main.PaymentTransaction).filter_by(id=topup["id"]).one()
    assert main.decide_payment(shop.id,topup_row.id,{"decision":"confirm_cash"},request,db)["status"] == "PAID"
    assert main.bill_public_dict(db,bill_cash)["remaining_paise"] == 0

    credit = main.choose_bill_payment(bill_credit.public_id, {"method":"UDHAR","customer_name":"Asha","customer_phone":"+919876543210","consent":True,"idempotency_key":"payment-credit-request1"}, db)
    assert credit["status"] == "CREDITED"
    customer = db.query(main.ShopCustomer).filter_by(shop_id=shop.id, phone="+919876543210").one()
    assert db.query(CreditLedgerEntry).filter_by(customer_id=customer.id, entry_type="charge").one().amount_paise == 10000

    scope = {"type":"http","method":"POST","path":f"/api/shops/{shop.id}/credit-customers/{customer.id}/repayments","headers":[],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    profile = main.get_credit_customer(shop.id, customer.id, Request(scope), db)
    assert profile["purchases"][0]["bill_id"] == bill_credit.public_id
    assert profile["purchases"][0]["payments"][0]["status"] == "CREDITED"
    repayment = main.record_credit_repayment(shop.id, customer.id, {"amount_paise":3000,"idempotency_key":"repayment-request-test1"}, Request(scope), db)
    assert repayment["status"] == "REPAID"
    entries = db.query(CreditLedgerEntry).filter_by(customer_id=customer.id).all()
    assert sum(e.amount_paise if e.entry_type == "charge" else -e.amount_paise for e in entries) == 7000
    summary = main.shop_analytics(shop.id, Request(scope), db)
    assert summary["pending_upi_paise"] == 10000
    assert summary["outstanding_credit_paise"] == 7000
    assert summary["pending_approvals"] == 0


def test_identity_cookie_is_http_only_and_server_revocable(db, monkeypatch):
    from http.cookies import SimpleCookie
    from starlette.requests import Request
    from starlette.responses import Response
    from app.models import IdentitySession, UserAccount

    owner = UserAccount(username="session-owner", display_name="Session Owner", password_hash="hash")
    db.add(owner); db.commit(); db.refresh(owner)
    response = Response(); main.set_identity_cookie(response, owner, db)
    cookie = SimpleCookie(); cookie.load(response.headers["set-cookie"])
    morsel = cookie[main.IDENTITY_COOKIE]
    assert morsel["httponly"]
    token = morsel.value
    scope = {"type":"http","method":"POST","path":"/api/identity/logout","headers":[(b"cookie",f"{main.IDENTITY_COOKIE}={token}".encode())],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    request = Request(scope); monkeypatch.setattr(main, "check_identity_request", lambda req: None)
    assert main.identity_user(request, db).id == owner.id
    main.identity_logout(request, Response(), db)
    assert db.query(IdentitySession).filter_by(user_id=owner.id).one().revoked_at is not None
    with pytest.raises(HTTPException): main.identity_user(request, db)


def test_tracked_stock_is_checked_at_submission_and_deducted_on_approval(db, monkeypatch):
    from starlette.requests import Request
    from app.models import UserAccount

    owner = UserAccount(username="stock-owner", display_name="Stock Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="Stock Shop", public_token="secure-stock-shop-token-01234567")
    db.add(shop); db.flush()
    product = Product(shop_id=shop.id, name="Oil"); db.add(product); db.flush()
    variety = ProductVariety(product_id=product.id, public_id="oil-one-litre-test", label="1 L", unit="bottle", price_paise=15000, stock_quantity=1)
    db.add(variety); db.commit()
    with pytest.raises(HTTPException) as exc:
        main.submit_public_bill(shop.public_token, {"idempotency_key":"stock-bill-request-0001","items":[{"product_id":product.id,"variety_id":variety.id,"quantity":2}]}, db)
    assert exc.value.status_code == 409
    bill = main.submit_public_bill(shop.public_token, {"idempotency_key":"stock-bill-request-0002","items":[{"product_id":product.id,"variety_id":variety.id,"quantity":1}]}, db)
    monkeypatch.setattr(main, "identity_user", lambda request, session: owner)
    monkeypatch.setattr(main, "check_identity_request", lambda request: None)
    scope = {"type":"http","method":"POST","path":f"/api/shops/{shop.id}/bills/decision","headers":[],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    bill_row = db.query(main.Bill).filter_by(public_id=bill["bill_id"]).one()
    main.decide_shop_bill(shop.id, bill_row.id, {"decision":"approve"}, Request(scope), db)
    db.refresh(variety)
    assert variety.stock_quantity == 0


def test_requested_bill_changes_create_reapproved_revision(db, monkeypatch):
    from starlette.requests import Request
    from app.models import UserAccount

    owner = UserAccount(username="revision-owner", display_name="Revision Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="Revision Shop", public_token="secure-revision-shop-token-123456")
    db.add(shop); db.flush()
    product = Product(shop_id=shop.id, name="Tea"); db.add(product); db.flush()
    variety = ProductVariety(product_id=product.id, public_id="tea-variety-test", label="Pack", unit="each", price_paise=2500)
    db.add(variety); db.commit()
    submitted = main.submit_public_bill(shop.public_token, {"idempotency_key":"revision-bill-request-01","items":[{"product_id":product.id,"variety_id":variety.id,"quantity":1}]}, db)
    bill = db.query(main.Bill).filter_by(public_id=submitted["bill_id"]).one()
    monkeypatch.setattr(main, "identity_user", lambda request, session: owner)
    monkeypatch.setattr(main, "check_identity_request", lambda request: None)
    scope = {"type":"http","method":"POST","path":"/decision","headers":[],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    request = Request(scope)
    main.decide_shop_bill(shop.id, bill.id, {"decision":"request_modification","note":"Increase quantity"}, request, db)
    payload = {"idempotency_key":"revision-resubmit-request-01","items":[{"product_id":product.id,"variety_id":variety.id,"quantity":3}]}
    revised = main.resubmit_modified_bill(bill.public_id, payload, db)
    duplicate = main.resubmit_modified_bill(bill.public_id, payload, db)
    assert revised["revision"] == 2
    assert revised["total_paise"] == 7500
    assert revised["status"] == "PENDING_OWNER_APPROVAL"
    assert duplicate["revision"] == 2
    main.decide_shop_bill(shop.id, bill.id, {"decision":"approve"}, request, db)
    with pytest.raises(HTTPException) as exc:
        main.resubmit_modified_bill(bill.public_id, {**payload,"idempotency_key":"new-revision-request-01"}, db)
    assert exc.value.status_code == 409


def test_product_image_upload_reencodes_validated_raster(tmp_path, db, monkeypatch):
    import asyncio
    from io import BytesIO
    from PIL import Image
    from starlette.requests import Request
    from app.models import UserAccount

    owner = UserAccount(username="image-owner", display_name="Image Owner", password_hash="hash")
    db.add(owner); db.flush()
    shop = Shop(owner_user_id=owner.id, name="Image Shop", public_token="secure-image-shop-token-1234567")
    db.add(shop); db.flush()
    product = Product(shop_id=shop.id, name="Apple"); db.add(product); db.commit()
    image_bytes = BytesIO(); Image.new("RGB", (2, 2), color="red").save(image_bytes, format="PNG")
    body = image_bytes.getvalue()
    headers = [(b"content-type", b"image/png"), (b"content-length", str(len(body)).encode())]
    scope = {"type":"http","method":"PUT","path":f"/api/shops/{shop.id}/products/{product.id}/image","headers":headers,"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    request = Request(scope, receive=lambda: asyncio.sleep(0, result={"type":"http.request","body":body,"more_body":False}))
    monkeypatch.setattr(main, "PRODUCT_IMAGE_DIR", tmp_path)
    monkeypatch.setattr(main, "identity_user", lambda req, session: owner)
    monkeypatch.setattr(main, "check_identity_request", lambda req: None)
    result = asyncio.run(main.upload_product_image(shop.id, product.id, request, db))
    saved = tmp_path / result["image_url"].split("/")[-1]
    assert saved.exists()
    with Image.open(saved) as decoded: assert decoded.size == (2, 2)
    logo_scope = {**scope, "path":f"/api/shops/{shop.id}/logo"}
    logo = asyncio.run(main.upload_shop_logo(shop.id, Request(logo_scope, receive=lambda: asyncio.sleep(0, result={"type":"http.request","body":body,"more_body":False})), db))
    assert logo["logo_url"].startswith("/media/product-images/shop-")


def test_shop_notifications_are_tenant_scoped(db, monkeypatch):
    from starlette.requests import Request
    from app.models import ShopNotification, UserAccount

    first = UserAccount(username="notice-first", display_name="First", password_hash="hash")
    second = UserAccount(username="notice-second", display_name="Second", password_hash="hash")
    db.add_all([first, second]); db.flush()
    one = Shop(owner_user_id=first.id, name="First Shop", public_token="notification-shop-first-123456")
    two = Shop(owner_user_id=second.id, name="Second Shop", public_token="notification-shop-second-12345")
    db.add_all([one, two]); db.flush()
    db.add(ShopNotification(shop_id=one.id, notification_type="qr_bill", title="Bill", description="Pending approval"))
    db.add(ShopNotification(shop_id=two.id, notification_type="qr_bill", title="Bill", description="Private other shop event")); db.commit()
    monkeypatch.setattr(main, "identity_user", lambda request, session: first)
    scope = {"type":"http","method":"GET","path":f"/api/shops/{one.id}/notifications","headers":[],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    own = main.list_shop_notifications(one.id, Request(scope), db)
    assert len(own) == 1
    with pytest.raises(HTTPException) as exc:
        main.list_shop_notifications(two.id, Request(scope), db)
    assert exc.value.status_code == 404


def test_identity_session_expires_after_idle_timeout(db):
    from starlette.requests import Request
    from app.models import IdentitySession, UserAccount
    from datetime import datetime, timedelta, timezone

    owner = UserAccount(username="idle-owner", display_name="Idle Owner", password_hash="hash")
    db.add(owner); db.flush()
    session = IdentitySession(user_id=owner.id, token_hash="a" * 64,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        last_seen_at=datetime.now(timezone.utc) - timedelta(minutes=31))
    db.add(session); db.commit()
    scope = {"type":"http","method":"GET","path":"/api/identity/status","headers":[(b"cookie",f"{main.IDENTITY_COOKIE}=some-token".encode())],"query_string":b"","server":("test",80),"client":("test",1234),"scheme":"http","http_version":"1.1"}
    import hashlib
    token = "some-token"
    session.token_hash = hashlib.sha256(token.encode()).hexdigest(); db.commit()
    with pytest.raises(HTTPException) as exc: main.identity_user(Request(scope), db)
    assert exc.value.status_code == 401
    db.refresh(session)
    assert session.revoked_at is not None


def test_security_middleware_enforces_origin_headers_and_login_rate_limit(db, monkeypatch):
    import asyncio
    from starlette.requests import Request
    from starlette.responses import Response
    from sqlalchemy.orm import Session

    monkeypatch.setattr(main, "SessionLocal", lambda: Session(bind=db.get_bind()))
    async def okay(request): return Response("ok")
    async def invoke(headers):
        scope = {"type":"http","method":"POST","path":"/api/identity/login","headers":headers,
            "query_string":b"","server":("test",80),"client":("rate-test",1234),"scheme":"http","http_version":"1.1"}
        return await main.browser_security(Request(scope), okay)
    missing = asyncio.run(invoke([]))
    assert missing.status_code == 403
    statuses = [asyncio.run(invoke([(b"origin",main.origin.encode())])).status_code for _ in range(9)]
    assert statuses[:8] == [200] * 8
    assert statuses[8] == 429


def test_http_owner_to_customer_cash_journey(db, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    monkeypatch.setattr(main, "secret", "test-session-secret-that-is-long-enough-12345")
    monkeypatch.setattr(main, "SessionLocal", lambda: Session(bind=db.get_bind()))
    def override_db():
        session = Session(bind=db.get_bind(), expire_on_commit=False)
        try: yield session
        finally: session.close()
    main.app.dependency_overrides[main.get_db] = override_db
    headers = {"Origin": main.origin, "X-CREDX-Request": "1"}
    try:
        with TestClient(main.app) as client:
            registered = client.post("/api/identity/register", headers=headers, json={
                "username":"journey-owner", "display_name":"Journey Owner", "email":"owner@example.com", "password":"a-strong-test-password"})
            assert registered.status_code == 200
            assert registered.json()["email"] == "owner@example.com"
            profile = client.patch("/api/identity/profile", headers=headers, json={
                "display_name":"Journey Shop Owner", "email":"shop-owner@example.com"})
            assert profile.status_code == 200
            assert profile.json()["display_name"] == "Journey Shop Owner"
            client.post("/api/identity/logout", headers=headers)
            assert client.get("/api/identity/status", headers=headers).json() == {"authenticated": False}
            logged_in = client.post("/api/identity/login", headers=headers, json={
                "username":"journey-owner", "password":"a-strong-test-password"})
            assert logged_in.status_code == 200
            assert logged_in.json()["email"] == "shop-owner@example.com"
            shop = client.post("/api/shops", headers=headers, json={"name":"Journey Shop", "upi_id":"journey@upi"})
            assert shop.status_code == 200
            shop_data = shop.json()
            settings = client.patch(f"/api/shops/{shop_data['id']}", headers=headers,
                json={"tax_bps":1800, "discount_bps":1000})
            assert settings.status_code == 200
            category = client.post(f"/api/shops/{shop_data['id']}/categories", headers=headers,
                json={"name":"Pantry"})
            assert category.status_code == 200
            product = client.post(f"/api/shops/{shop_data['id']}/products", headers=headers, json={
                "name":"Flour", "category_id":category.json()["id"],
                "varieties":[{"label":"1 kg","unit":"bag","price_paise":7200,"stock_quantity":4}]})
            assert product.status_code == 200
            added_variety = client.post(f"/api/shops/{shop_data['id']}/products/{product.json()['id']}/varieties",
                headers=headers, json={"label":"2 kg","unit":"bag","price_paise":14000,"stock_quantity":2})
            assert added_variety.status_code == 200
            catalog = client.get(f"/api/public/shops/{shop_data['public_token']}")
            assert catalog.status_code == 200
            assert len(catalog.json()["products"][0]["varieties"]) == 2
            variety = catalog.json()["products"][0]["varieties"][0]
            bill = client.post(f"/api/public/shops/{shop_data['public_token']}/bills", headers={"Origin":main.origin}, json={
                "idempotency_key":"http-journey-bill-001", "customer_name":"Neha", "customer_phone":"9876543210",
                "items":[{"product_id":product.json()["id"],"variety_id":variety["id"],"quantity":2,"price_paise":1}]})
            assert bill.status_code == 200
            assert bill.json()["subtotal_paise"] == 14400
            assert bill.json()["discount_paise"] == 1440
            assert bill.json()["tax_paise"] == 2333
            assert bill.json()["total_paise"] == 15293
            approval_alerts = client.get("/api/shops/pending-approvals")
            assert approval_alerts.status_code == 200
            assert len(approval_alerts.json()) == 1
            assert approval_alerts.json()[0]["bill_id"] == bill.json()["bill_id"]
            owner_bills = client.get(f"/api/shops/{shop_data['id']}/bills")
            bill_record = next(item for item in owner_bills.json() if item["bill_id"] == bill.json()["bill_id"])
            approval = client.post(f"/api/shops/{shop_data['id']}/bills/{bill_record['id']}/decision", headers=headers, json={"decision":"approve"})
            assert approval.status_code == 200
            payment = client.post(f"/api/public/bills/{bill.json()['bill_id']}/payments", headers={"Origin":main.origin}, json={
                "method":"CASH","cash_received_paise":16000,"idempotency_key":"http-journey-cash-001"})
            assert payment.status_code == 200
            assert payment.json()["change_paise"] == 707
            verify = client.post(f"/api/shops/{shop_data['id']}/payments/{payment.json()['id']}/decision", headers=headers, json={"decision":"confirm_cash"})
            assert verify.status_code == 200 and verify.json()["status"] == "PAID"
            status = client.get(f"/api/public/bills/{bill.json()['bill_id']}")
            assert status.json()["remaining_paise"] == 0
            analytics = client.get(f"/api/shops/{shop_data['id']}/analytics")
            assert analytics.status_code == 200
            assert analytics.json()["sales_paise"] == 15293
            breakdown = client.get(f"/api/shops/{shop_data['id']}/analytics/breakdown")
            assert breakdown.status_code == 200
            assert breakdown.json()["categories"][0]["name"] == "Pantry"
            assert breakdown.json()["discount_paise"] == 1440
            removed = client.post(f"/api/shops/{shop_data['id']}/products/{product.json()['id']}/varieties/{variety['id']}/archive",
                headers=headers)
            assert removed.status_code == 200
            assert len(client.get(f"/api/public/shops/{shop_data['public_token']}").json()["products"][0]["varieties"]) == 1
            assert client.get(f"/api/public/bills/{bill.json()['bill_id']}").json()["items"][0]["unit_price_paise"] == 7200
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)
