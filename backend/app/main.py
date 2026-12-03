import csv
import hmac
import io
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .config import load_local_env
from .models import AuditLog, Customer, OwnerNotification, ReminderLog, Transaction
from .schemas import CustomerIn, TransactionIn

load_local_env(Path(__file__).resolve().parents[1] / ".env")
app = FastAPI(title="SANTOSH SaaS API", version="0.1.0")
origin = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
app.add_middleware(CORSMiddleware, allow_origins=[origin], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
Base.metadata.create_all(bind=engine)
secret = os.getenv("SESSION_SECRET", "")
serializer = URLSafeTimedSerializer(secret or "local-development-secret-change-this")


def owner_required(request: Request):
    token = request.cookies.get("santosh_session")
    if not token or not secret:
        raise HTTPException(401, "Please sign in to continue.")
    try:
        if serializer.loads(token, max_age=60 * 60 * 12) != "owner": raise HTTPException(401, "Please sign in again.")
    except (BadSignature, SignatureExpired):
        raise HTTPException(401, "Your session expired. Please sign in again.")


def signed_in(_=Depends(owner_required)):
    return True


def balances(db: Session, customer_id: int | None = None):
    q = select(Transaction.transaction_type, func.sum(Transaction.amount)).where(Transaction.is_reversed.is_(False))
    if customer_id is not None: q = q.where(Transaction.customer_id == customer_id)
    rows = db.execute(q.group_by(Transaction.transaction_type)).all()
    totals = {kind: (amount or Decimal("0.00")) for kind, amount in rows}
    given, received = totals.get("given", Decimal("0.00")), totals.get("received", Decimal("0.00"))
    return {"total_given": given, "total_received": received, "balance": given - received}


def customer_dict(db: Session, c: Customer):
    b = balances(db, c.id)
    last = db.scalar(select(func.max(Transaction.transaction_date)).where(Transaction.customer_id == c.id, Transaction.is_reversed.is_(False)))
    return {"id": c.id, "name": c.name, "mobile_number": c.mobile_number, "address": c.address, "notes": c.notes, "status": c.status, "created_at": c.created_at, "updated_at": c.updated_at, **b, "last_transaction_date": last}


def transaction_dict(t: Transaction, customer: Customer):
    return {"id": t.id, "customer_id": t.customer_id, "customer_name": customer.name, "mobile_number": t.mobile_snapshot, "transaction_type": t.transaction_type, "amount": t.amount, "reason": t.reason, "transaction_date": t.transaction_date, "payment_method": t.payment_method, "notes": t.notes, "created_at": t.created_at, "is_reversed": t.is_reversed}


@app.get("/api/health")
def health(): return {"status": "ok"}


def owner_today(): return datetime.now(ZoneInfo("Asia/Kolkata")).date()


@app.get("/api/auth/status")
def auth_status(request: Request):
    try: owner_required(request); return {"authenticated": True, "owner_name": os.getenv("OWNER_NAME", "Owner")}
    except HTTPException: return {"authenticated": False}


@app.post("/api/auth/login")
def login(payload: dict, response: Response):
    password = os.getenv("OWNER_PASSWORD", "")
    if not secret or not password: raise HTTPException(503, "Set OWNER_PASSWORD and SESSION_SECRET in backend/.env before signing in.")
    if not hmac.compare_digest(str(payload.get("password", "")), password): raise HTTPException(401, "That password did not match.")
    response.set_cookie("santosh_session", serializer.dumps("owner"), httponly=True, secure=os.getenv("COOKIE_SECURE", "false").lower() == "true", samesite="strict", max_age=43200, path="/")
    return {"authenticated": True, "owner_name": os.getenv("OWNER_NAME", "Owner")}


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie("santosh_session", path="/")
    return {"authenticated": False}


@app.get("/api/dashboard", dependencies=[Depends(signed_in)])
def dashboard(db: Session = Depends(get_db)):
    active = db.scalar(select(func.count(Customer.id)).where(Customer.status == "active")) or 0
    b = balances(db)
    tx = db.execute(select(Transaction, Customer).join(Customer).where(Transaction.is_reversed.is_(False)).order_by(Transaction.transaction_date.desc(), Transaction.id.desc()).limit(8)).all()
    today = owner_today()
    week = weekly_data(db, today - timedelta(days=today.weekday()), today - timedelta(days=today.weekday()) + timedelta(days=6))
    return {"active_customers": active, **b, "recent_transactions": [transaction_dict(t, c) for t, c in tx], "this_week": week, "pending_customers": pending_customers(db)}


@app.get("/api/customers", dependencies=[Depends(signed_in)])
def list_customers(search: str = "", include_archived: bool = False, db: Session = Depends(get_db)):
    q = select(Customer)
    if not include_archived: q = q.where(Customer.status == "active")
    if search.strip():
        term = f"%{search.strip()}%"
        q = q.where((Customer.name.ilike(term)) | (Customer.mobile_number.ilike(term)))
    return [customer_dict(db, c) for c in db.scalars(q.order_by(Customer.name)).all()]


@app.post("/api/customers", dependencies=[Depends(signed_in)])
def create_customer(payload: CustomerIn, db: Session = Depends(get_db)):
    existing = db.scalar(select(Customer).where(Customer.mobile_number == payload.mobile_number, Customer.status == "active"))
    if existing: raise HTTPException(409, "A customer with this mobile number already exists.")
    c = Customer(**payload.model_dump())
    db.add(c); db.flush(); db.add(AuditLog(action="created", entity_type="customer", entity_id=str(c.id), new_value=c.name)); db.commit(); db.refresh(c)
    return customer_dict(db, c)


@app.get("/api/customers/{customer_id}", dependencies=[Depends(signed_in)])
def get_customer(customer_id: int, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c: raise HTTPException(404, "Customer not found.")
    result = customer_dict(db, c)
    tx = db.execute(select(Transaction).where(Transaction.customer_id == customer_id).order_by(Transaction.transaction_date.desc(), Transaction.id.desc()))
    result["transactions"] = [transaction_dict(t, c) for t in tx.scalars()]
    result["reminders"] = [{"id": r.id, "message": r.message, "status": r.status, "mobile_number": r.mobile_number, "created_at": r.created_at} for r in db.scalars(select(ReminderLog).where(ReminderLog.customer_id == customer_id).order_by(ReminderLog.created_at.desc()).limit(30)).all()]
    return result


@app.put("/api/customers/{customer_id}", dependencies=[Depends(signed_in)])
def update_customer(customer_id: int, payload: CustomerIn, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c: raise HTTPException(404, "Customer not found.")
    duplicate = db.scalar(select(Customer).where(Customer.mobile_number == payload.mobile_number, Customer.id != customer_id, Customer.status == "active"))
    if duplicate: raise HTTPException(409, "Another customer already uses this mobile number.")
    previous = f"{c.name}|{c.mobile_number}"
    for k, v in payload.model_dump().items(): setattr(c, k, v)
    db.add(AuditLog(action="updated", entity_type="customer", entity_id=str(c.id), previous_value=previous, new_value=f"{c.name}|{c.mobile_number}")); db.commit(); db.refresh(c)
    return customer_dict(db, c)


@app.post("/api/customers/{customer_id}/archive", dependencies=[Depends(signed_in)])
def archive_customer(customer_id: int, db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c: raise HTTPException(404, "Customer not found.")
    c.status = "archived"; db.add(AuditLog(action="archived", entity_type="customer", entity_id=str(c.id))); db.commit()
    return {"status": "archived"}


@app.get("/api/transactions", dependencies=[Depends(signed_in)])
def list_transactions(customer_id: int | None = None, transaction_type: str | None = None, start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    if start and end and start > end: raise HTTPException(422, "Start date must be on or before end date.")
    q = select(Transaction, Customer).join(Customer).order_by(Transaction.transaction_date.desc(), Transaction.id.desc())
    if customer_id: q = q.where(Transaction.customer_id == customer_id)
    if transaction_type in {"given", "received"}: q = q.where(Transaction.transaction_type == transaction_type)
    if start: q = q.where(Transaction.transaction_date >= start)
    if end: q = q.where(Transaction.transaction_date <= end)
    return [transaction_dict(t, c) for t, c in db.execute(q).all()]


@app.post("/api/transactions", dependencies=[Depends(signed_in)])
def create_transaction(payload: TransactionIn, db: Session = Depends(get_db)):
    existing = db.scalar(select(Transaction).where(Transaction.idempotency_key == payload.idempotency_key))
    if existing: return transaction_dict(existing, db.get(Customer, existing.customer_id))
    c = db.get(Customer, payload.customer_id)
    if not c or c.status != "active": raise HTTPException(404, "Choose an active customer.")
    if payload.transaction_type == "received":
        due = max(Decimal("0.00"), balances(db, c.id)["balance"])
        if payload.amount > due and not payload.allow_credit:
            raise HTTPException(409, f"This is ₹{payload.amount - due} more than the pending balance. Confirm to record the extra as customer credit.", headers={"X-Credit-Confirmation": "required"})
    t = Transaction(mobile_snapshot=c.mobile_number, **payload.model_dump(exclude={"allow_credit"}))
    db.add(t); db.flush()
    db.add(AuditLog(action="created", entity_type="transaction", entity_id=str(t.id), new_value=f"{t.transaction_type}|{t.amount}|{t.reason}"))
    note_type = "customer_repayment" if t.transaction_type == "received" else "new_transaction"
    db.add(OwnerNotification(notification_type=note_type, title="Payment received" if t.transaction_type == "received" else "Money given", description=f"{c.name} · ₹{t.amount} · {t.reason}", related_customer_id=c.id))
    db.commit(); db.refresh(t)
    return transaction_dict(t, c)


@app.post("/api/transactions/{transaction_id}/reverse", dependencies=[Depends(signed_in)])
def reverse_transaction(transaction_id: int, payload: dict, db: Session = Depends(get_db)):
    original = db.get(Transaction, transaction_id)
    reason = str(payload.get("reason", "")).strip()
    if not original: raise HTTPException(404, "Transaction not found.")
    if original.is_reversed or original.linked_transaction_id: raise HTTPException(409, "This transaction has already been reversed.")
    if len(reason) < 3: raise HTTPException(422, "Add a reason for this correction.")
    c = db.get(Customer, original.customer_id)
    original.is_reversed = True
    correction = Transaction(customer_id=original.customer_id, mobile_snapshot=original.mobile_snapshot,
        transaction_type="reversal", amount=original.amount,
        reason=f"Correction: {reason}"[:240], transaction_date=owner_today(), linked_transaction_id=original.id)
    db.add(correction); db.flush()
    original.linked_transaction_id = correction.id
    db.add(AuditLog(action="reversed", entity_type="transaction", entity_id=str(original.id), previous_value=f"{original.transaction_type}|{original.amount}", new_value=f"{correction.transaction_type}|{correction.amount}|{reason}"))
    db.commit()
    return {"status": "reversed", "correction": transaction_dict(correction, c)}


def weekly_data(db: Session, start: date, end: date):
    rows = db.execute(select(Transaction.transaction_type, func.sum(Transaction.amount), func.count(Transaction.id)).where(Transaction.is_reversed.is_(False), Transaction.transaction_date >= start, Transaction.transaction_date <= end).group_by(Transaction.transaction_type)).all()
    sums = {kind: (total or Decimal("0.00")) for kind, total, _ in rows}; counts = {kind: count for kind, _, count in rows}
    given, received = sums.get("given", Decimal("0.00")), sums.get("received", Decimal("0.00"))
    tx = db.execute(select(Transaction, Customer).join(Customer).where(Transaction.is_reversed.is_(False), Transaction.transaction_date >= start, Transaction.transaction_date <= end).order_by(Transaction.amount.desc())).all()
    return {"start": start, "end": end, "total_given": given, "total_received": received, "net_cash_movement": received - given, "given_count": counts.get("given", 0), "received_count": counts.get("received", 0), "highest_given": max((t.amount for t, _ in tx if t.transaction_type == "given"), default=Decimal("0.00")), "highest_received": max((t.amount for t, _ in tx if t.transaction_type == "received"), default=Decimal("0.00")), "transactions": [transaction_dict(t, c) for t, c in tx]}


@app.get("/api/reports/weekly", dependencies=[Depends(signed_in)])
def weekly_report(start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    today = owner_today()
    end = end or today - timedelta(days=today.weekday()) + timedelta(days=6)
    start = start or end - timedelta(days=6)
    if start > end: raise HTTPException(422, "Start date must be on or before end date.")
    return weekly_data(db, start, end)


@app.get("/api/reports/monthly", dependencies=[Depends(signed_in)])
def monthly_report(year: int | None = None, month: int | None = None, db: Session = Depends(get_db)):
    today = owner_today(); year = year or today.year; month = month or today.month
    if month < 1 or month > 12: raise HTTPException(422, "Month must be from 1 to 12.")
    start = date(year, month, 1)
    end = date(year + (month == 12), 1 if month == 12 else month + 1, 1) - timedelta(days=1)
    return weekly_data(db, start, end)


def pending_customers(db: Session):
    customers = db.scalars(select(Customer)).all()
    pending = []
    today = owner_today()
    for c in customers:
        b = balances(db, c.id)
        if b["balance"] <= 0: continue
        last_given = db.scalar(select(func.max(Transaction.transaction_date)).where(Transaction.customer_id == c.id, Transaction.transaction_type == "given", Transaction.is_reversed.is_(False)))
        last_received = db.scalar(select(func.max(Transaction.transaction_date)).where(Transaction.customer_id == c.id, Transaction.transaction_type == "received", Transaction.is_reversed.is_(False)))
        anchor = last_received or last_given or today
        age = max(0, (today - anchor).days)
        pending.append({"customer_id": c.id, "name": c.name, "mobile_number": c.mobile_number, "balance": b["balance"], "days_pending": age, "age_category": "0–7 days" if age <= 7 else "8–30 days" if age <= 30 else "31–60 days" if age <= 60 else "More than 60 days", "last_transaction_date": db.scalar(select(func.max(Transaction.transaction_date)).where(Transaction.customer_id == c.id, Transaction.is_reversed.is_(False))), "last_repayment_date": last_received})
    return sorted(pending, key=lambda x: (x["days_pending"] < 31, -x["days_pending"]))


@app.get("/api/reminders/pending", dependencies=[Depends(signed_in)])
def pending_report(db: Session = Depends(get_db)):
    rows = pending_customers(db)
    return {"customers": rows, "total_outstanding": sum((r["balance"] for r in rows), Decimal("0.00"))}


@app.get("/api/notifications", dependencies=[Depends(signed_in)])
def notifications(db: Session = Depends(get_db)):
    return [{"id": n.id, "notification_type": n.notification_type, "title": n.title, "description": n.description, "related_customer_id": n.related_customer_id, "is_read": n.is_read, "created_at": n.created_at} for n in db.scalars(select(OwnerNotification).order_by(OwnerNotification.created_at.desc()).limit(100)).all()]


@app.post("/api/notifications/{notification_id}/reviewed", dependencies=[Depends(signed_in)])
def mark_reviewed(notification_id: int, db: Session = Depends(get_db)):
    n = db.get(OwnerNotification, notification_id)
    if not n: raise HTTPException(404, "Notification not found.")
    n.is_read = True; db.commit(); return {"status": "reviewed"}


@app.post("/api/reminders/log", dependencies=[Depends(signed_in)])
def log_reminder(payload: dict, db: Session = Depends(get_db)):
    c = db.get(Customer, payload.get("customer_id"))
    if not c: raise HTTPException(404, "Customer not found.")
    status = payload.get("status", "drafted")
    if status not in {"drafted", "opened", "sent_manual"}: raise HTTPException(422, "Choose a supported reminder status.")
    r = ReminderLog(customer_id=c.id, mobile_number=c.mobile_number, message=str(payload.get("message", ""))[:2000], status=status)
    db.add(r); db.commit(); db.refresh(r)
    return {"id": r.id, "status": r.status, "mobile_number": r.mobile_number}


@app.get("/api/reports/export.csv", dependencies=[Depends(signed_in)])
def export_csv(start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    if start and end and start > end: raise HTTPException(422, "Start date must be on or before end date.")
    q = select(Transaction, Customer).join(Customer).order_by(Transaction.transaction_date.desc(), Transaction.id.desc())
    if start: q = q.where(Transaction.transaction_date >= start)
    if end: q = q.where(Transaction.transaction_date <= end)
    stream = io.StringIO(); writer = csv.writer(stream)
    writer.writerow(["Transaction ID", "Customer", "Mobile", "Type", "Amount INR", "Reason", "Payment Method", "Transaction Date", "Recorded At", "Reversed"])
    for t, c in db.execute(q).all(): writer.writerow([t.id, c.name, t.mobile_snapshot, t.transaction_type, f"{t.amount:.2f}", t.reason, t.payment_method or "", t.transaction_date.isoformat(), t.created_at.isoformat(), "yes" if t.is_reversed else "no"])
    return StreamingResponse(iter([stream.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=santosh-transactions.csv"})


@app.get("/api/reports/export.pdf", dependencies=[Depends(signed_in)])
def export_pdf(start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet
    except ImportError:
        raise HTTPException(503, "PDF export is unavailable until reportlab is installed. Other reports continue to work.")
    if start and end and start > end: raise HTTPException(422, "Start date must be on or before end date.")
    q = select(Transaction, Customer).join(Customer).order_by(Transaction.transaction_date.desc(), Transaction.id.desc())
    if start: q = q.where(Transaction.transaction_date >= start)
    if end: q = q.where(Transaction.transaction_date <= end)
    output = io.BytesIO(); doc = SimpleDocTemplate(output, pagesize=landscape(A4), title="SANTOSH Khata transaction report", rightMargin=28, leftMargin=28, topMargin=28, bottomMargin=28)
    styles = getSampleStyleSheet(); story = [Paragraph("SANTOSH · Transaction report", styles["Title"]), Paragraph(f"Period: {start or 'All dates'} – {end or 'Today'} · Generated {owner_today().isoformat()}", styles["Normal"]), Spacer(1, 14)]
    data = [["Date", "Customer", "Mobile", "Type", "Amount (INR)", "Reason", "Method", "Status"]]
    for t, c in db.execute(q).all():
        data.append([t.transaction_date.isoformat(), c.name[:28], t.mobile_snapshot, t.transaction_type.title(), f"{t.amount:.2f}", t.reason[:50], t.payment_method or "—", "Reversed" if t.is_reversed else "Valid"])
    table = Table(data, repeatRows=1, colWidths=[60, 90, 95, 55, 70, 180, 70, 55])
    table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#172B4D")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("FONTSIZE", (0,0), (-1,-1), 8), ("GRID", (0,0), (-1,-1), .35, colors.HexColor("#DCE3EC")), ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F5F8FB")]), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 5), ("RIGHTPADDING", (0,0), (-1,-1), 5), ("TOPPADDING", (0,0), (-1,-1), 6), ("BOTTOMPADDING", (0,0), (-1,-1), 6)]))
    story.append(table); doc.build(story); output.seek(0)
    return StreamingResponse(output, media_type="application/pdf", headers={"Content-Disposition": "attachment; filename=santosh-transactions.pdf"})
