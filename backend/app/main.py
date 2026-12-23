import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
from urllib.parse import urlencode
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import SessionLocal, get_db
from .config import load_local_env
from .models import (AuditLog, Bill, BillItem, CreditLedgerEntry, Customer, IdentitySession,
    OwnerNotification, PaymentTransaction, Product, ProductCategory, ProductVariety,
    RateLimitEvent, ReminderLog, Shop, ShopCustomer, ShopNotification, Transaction, UserAccount)
from .schemas import CustomerIn, TransactionIn

load_local_env(Path(__file__).resolve().parents[1] / ".env")
app = FastAPI(title="CREDX API", version="0.1.0")
origin = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
app.add_middleware(CORSMiddleware, allow_origins=[origin], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
PRODUCT_IMAGE_DIR = Path(os.getenv("PRODUCT_IMAGE_DIR", str(Path(__file__).resolve().parents[1] / "data" / "product-images"))).resolve()
PRODUCT_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/product-images", StaticFiles(directory=PRODUCT_IMAGE_DIR), name="product-images")


@app.middleware("http")
async def browser_security(request: Request, call_next):
    # Cookie-authenticated browser mutations must come from the configured UI
    # origin. The custom header below remains an additional identity check.
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
        request_origin = request.headers.get("origin")
        if request_origin != origin:
            return Response(status_code=403, content="Request origin is not allowed.")
        fetch_site = request.headers.get("sec-fetch-site")
        if fetch_site in {"cross-site", "same-site"} and request_origin != origin:
            return Response(status_code=403, content="Cross-site requests are not allowed.")
    path = request.url.path
    limit = None
    if path in {"/api/identity/login", "/api/identity/register", "/api/auth/login"} and request.method == "POST": limit = ("auth", 8, 900)
    elif re.fullmatch(r"/api/public/shops/[^/]+/bills", path) and request.method == "POST": limit = ("bill_submit", 12, 600)
    elif re.fullmatch(r"/api/public/bills/[^/]+/payments", path) and request.method == "POST": limit = ("payment_submit", 8, 600)
    elif re.fullmatch(r"/api/public/bills/[^/]+/cancel", path) and request.method == "POST": limit = ("bill_cancel", 8, 600)
    elif re.fullmatch(r"/api/shops/\d+/qr/rotate", path) and request.method == "POST": limit = ("qr_rotate", 4, 3600)
    elif re.fullmatch(r"/api/public/bills/[^/]+", path) and request.method == "GET": limit = ("bill_lookup", 60, 60)
    if limit:
        action, maximum, seconds = limit
        client = request.client.host if request.client else "unknown"
        digest = hmac.new((secret or "local-development-only").encode(), f"{action}:{client}".encode(), hashlib.sha256).hexdigest()
        bucket = f"{action}:{digest}"
        now = datetime.now(timezone.utc); cutoff = now - timedelta(seconds=seconds)
        with SessionLocal() as rate_db:
            count = rate_db.scalar(select(func.count(RateLimitEvent.id)).where(RateLimitEvent.bucket_key == bucket, RateLimitEvent.created_at >= cutoff)) or 0
            if count >= maximum:
                return Response(status_code=429, content="Too many requests. Try again later.", headers={"Retry-After": str(seconds)})
            rate_db.add(RateLimitEvent(bucket_key=bucket, created_at=now))
            rate_db.execute(delete(RateLimitEvent).where(RateLimitEvent.created_at < now - timedelta(days=1)))
            rate_db.commit()
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'")
    if os.getenv("COOKIE_SECURE", "false").lower() == "true":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response

secret = os.getenv("SESSION_SECRET", "")
if os.getenv("ENVIRONMENT", "").strip().lower() == "production":
    if len(secret) < 32:
        raise RuntimeError("Production requires a random SESSION_SECRET of at least 32 characters.")
    if os.getenv("COOKIE_SECURE", "false").lower() != "true":
        raise RuntimeError("Production requires COOKIE_SECURE=true.")
    if os.getenv("COOKIE_SAMESITE", "").lower() not in {"none", "lax"}:
        raise RuntimeError("Production requires COOKIE_SAMESITE=none or lax.")
    if not os.getenv("FRONTEND_ORIGIN", "").startswith("https://"):
        raise RuntimeError("Production requires an HTTPS FRONTEND_ORIGIN.")
serializer = URLSafeTimedSerializer(secret or "local-development-secret-change-this")
IDENTITY_COOKIE = "credx_identity"
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "strict").lower()
if COOKIE_SAMESITE not in {"strict", "lax", "none"}: COOKIE_SAMESITE = "strict"


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
    return f"{salt.hex()}:{digest.hex()}"


def password_matches(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split(":", 1)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 310_000).hex()
        return hmac.compare_digest(actual, digest_hex)
    except (ValueError, TypeError):
        return False


def identity_user(request: Request, db: Session, admin: bool = False) -> UserAccount:
    token = request.cookies.get(IDENTITY_COOKIE)
    token_hash = hashlib.sha256(token.encode()).hexdigest() if token else ""
    session = db.scalar(select(IdentitySession).where(IdentitySession.token_hash == token_hash,
        IdentitySession.revoked_at.is_(None))) if token else None
    expires = session.expires_at if session else None
    if expires and expires.tzinfo is None: expires = expires.replace(tzinfo=timezone.utc)
    if not session or not expires or expires <= datetime.now(timezone.utc):
        raise HTTPException(401, "Please sign in to continue.")
    now = datetime.now(timezone.utc)
    last_seen = session.last_seen_at or session.created_at
    if last_seen.tzinfo is None: last_seen = last_seen.replace(tzinfo=timezone.utc)
    if now - last_seen > timedelta(minutes=30):
        session.revoked_at = now; db.commit()
        raise HTTPException(401, "Your session expired after inactivity. Please sign in again.")
    if now - last_seen > timedelta(minutes=2):
        session.last_seen_at = now; db.commit()
    user = db.get(UserAccount, session.user_id)
    if not user or not user.is_active:
        raise HTTPException(401, "Please sign in to continue.")
    if admin and user.role != "admin":
        raise HTTPException(403, "Admin access is required.")
    return user


def set_identity_cookie(response: Response, user: UserAccount, db: Session):
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.add(IdentitySession(user_id=user.id, token_hash=hashlib.sha256(token.encode()).hexdigest(),
        expires_at=now + timedelta(hours=12), last_seen_at=now))
    db.commit()
    response.set_cookie(IDENTITY_COOKIE, token, httponly=True,
        secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE, max_age=43200, path="/")


def check_identity_request(request: Request):
    if not secret or len(secret) < 32:
        raise HTTPException(503, "Set a random SESSION_SECRET of at least 32 characters before using cloud accounts.")
    if request.headers.get("x-credx-request") != "1":
        raise HTTPException(403, "This request could not be verified.")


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


def identity_account_dict(user: UserAccount):
    return {"authenticated": True, "id": user.id, "username": user.username,
        "display_name": user.display_name, "email": user.email, "role": user.role}


def clean_account_email(value):
    email = str(value or "").strip().lower()
    if not email: return None
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(422, "Enter a valid email address.")
    return email


@app.get("/api/auth/status")
def auth_status(request: Request):
    try: owner_required(request); return {"authenticated": True, "owner_name": os.getenv("OWNER_NAME", "Owner")}
    except HTTPException: return {"authenticated": False}


@app.post("/api/auth/login")
def login(payload: dict, response: Response):
    password = os.getenv("OWNER_PASSWORD", "")
    if not secret or not password: raise HTTPException(503, "Set OWNER_PASSWORD and SESSION_SECRET in backend/.env before signing in.")
    if not hmac.compare_digest(str(payload.get("password", "")), password): raise HTTPException(401, "That password did not match.")
    response.set_cookie("santosh_session", serializer.dumps("owner"), httponly=True, secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE, max_age=43200, path="/")
    return {"authenticated": True, "owner_name": os.getenv("OWNER_NAME", "Owner")}


@app.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie("santosh_session", path="/")
    return {"authenticated": False}


@app.post("/api/identity/register")
def identity_register(payload: dict, request: Request, response: Response, db: Session = Depends(get_db)):
    check_identity_request(request)
    username = str(payload.get("username", "")).strip().lower()
    display_name = " ".join(str(payload.get("display_name", "")).split())
    email = clean_account_email(payload.get("email"))
    password = str(payload.get("password", ""))
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,47}", username):
        raise HTTPException(422, "Username must be 3–48 letters, numbers, dots, dashes, or underscores.")
    if not display_name or len(display_name) > 100: raise HTTPException(422, "Enter a name up to 100 characters.")
    if len(password) < 8 or len(password) > 128: raise HTTPException(422, "Password must be between 8 and 128 characters.")
    if username == os.getenv("ADMIN_USERNAME", "").strip().lower(): raise HTTPException(409, "That username is reserved.")
    if db.scalar(select(UserAccount.id).where(UserAccount.username == username)):
        raise HTTPException(409, "That username is already in use.")
    if email and db.scalar(select(UserAccount.id).where(UserAccount.email == email)):
        raise HTTPException(409, "That email address is already linked to an account.")
    user = UserAccount(username=username, display_name=display_name, email=email, password_hash=password_hash(password), role="user", last_seen_at=datetime.now(timezone.utc))
    db.add(user)
    try: db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(409, "That username is already in use.")
    db.refresh(user); set_identity_cookie(response, user, db)
    return identity_account_dict(user)


@app.post("/api/identity/login")
def identity_login(payload: dict, request: Request, response: Response, db: Session = Depends(get_db)):
    check_identity_request(request)
    username = str(payload.get("username", "")).strip().lower()
    password = str(payload.get("password", ""))
    admin_name = os.getenv("ADMIN_USERNAME", "").strip().lower()
    admin_password = os.getenv("ADMIN_PASSWORD", "")
    if admin_name and admin_password and username == admin_name:
        user = db.scalar(select(UserAccount).where(UserAccount.username == admin_name))
        if not user:
            user = UserAccount(username=admin_name, display_name=os.getenv("ADMIN_NAME", "CREDX Admin"), password_hash=password_hash(admin_password), role="admin", last_seen_at=datetime.now(timezone.utc))
            db.add(user); db.commit(); db.refresh(user)
        elif user.role != "admin":
            raise HTTPException(409, "The configured admin username is already assigned to a regular account.")
        elif not password_matches(admin_password, user.password_hash):
            user.password_hash = password_hash(admin_password); db.commit()
        if not hmac.compare_digest(password, admin_password): raise HTTPException(401, "Username or password did not match.")
    else:
        user = db.scalar(select(UserAccount).where(UserAccount.username == username))
        if not user or not user.is_active or not password_matches(password, user.password_hash):
            raise HTTPException(401, "Username or password did not match, or the account is disabled.")
    if not user.is_active: raise HTTPException(401, "This account is disabled.")
    user.last_seen_at = datetime.now(timezone.utc); db.commit(); set_identity_cookie(response, user, db)
    return identity_account_dict(user)


@app.get("/api/identity/status")
def identity_status(request: Request, db: Session = Depends(get_db)):
    try:
        user = identity_user(request, db)
        return identity_account_dict(user)
    except HTTPException:
        return {"authenticated": False}


@app.patch("/api/identity/profile")
def identity_update_profile(payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request)
    user = identity_user(request, db)
    display_name = " ".join(str(payload.get("display_name", user.display_name)).split())
    email = clean_account_email(payload.get("email", user.email))
    if not display_name or len(display_name) > 100:
        raise HTTPException(422, "Enter a name up to 100 characters.")
    if email and db.scalar(select(UserAccount.id).where(UserAccount.email == email, UserAccount.id != user.id)):
        raise HTTPException(409, "That email address is already linked to an account.")
    user.display_name = display_name
    user.email = email
    db.commit()
    db.refresh(user)
    return identity_account_dict(user)


@app.post("/api/identity/heartbeat")
def identity_heartbeat(request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db)
    token = request.cookies.get(IDENTITY_COOKIE)
    session = db.scalar(select(IdentitySession).where(IdentitySession.token_hash == hashlib.sha256(token.encode()).hexdigest(), IdentitySession.revoked_at.is_(None))) if token else None
    if session: session.last_seen_at = datetime.now(timezone.utc)
    user.last_seen_at = datetime.now(timezone.utc); db.commit()
    return {"status": "ok", "last_seen_at": user.last_seen_at}


@app.post("/api/identity/logout")
def identity_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    check_identity_request(request)
    token = request.cookies.get(IDENTITY_COOKIE)
    if token:
        session = db.scalar(select(IdentitySession).where(IdentitySession.token_hash == hashlib.sha256(token.encode()).hexdigest(), IdentitySession.revoked_at.is_(None)))
        if session: session.revoked_at = datetime.now(timezone.utc); db.commit()
    response.delete_cookie(IDENTITY_COOKIE, path="/")
    return {"authenticated": False}


@app.get("/api/admin/users")
def admin_users(request: Request, db: Session = Depends(get_db)):
    identity_user(request, db, admin=True)
    now = datetime.now(timezone.utc)
    rows = db.scalars(select(UserAccount).order_by(UserAccount.created_at.desc())).all()
    return [{"id": u.id, "username": u.username, "display_name": u.display_name,
        "role": u.role, "is_active": u.is_active, "created_at": u.created_at,
        "last_seen_at": u.last_seen_at,
        "presence": "active" if u.last_seen_at and (now - (u.last_seen_at.replace(tzinfo=timezone.utc) if u.last_seen_at.tzinfo is None else u.last_seen_at)).total_seconds() <= 300 else "inactive"} for u in rows]


@app.patch("/api/admin/users/{user_id}")
def set_account_active(user_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request)
    admin = identity_user(request, db, admin=True)
    if "is_active" not in payload or not isinstance(payload["is_active"], bool): raise HTTPException(422, "Choose an enabled or disabled status.")
    if user_id == admin.id and not payload["is_active"]: raise HTTPException(409, "You cannot disable your own admin account.")
    user = db.get(UserAccount, user_id)
    if not user: raise HTTPException(404, "User not found.")
    user.is_active = payload["is_active"]; db.commit()
    if not user.is_active:
        db.query(IdentitySession).filter(IdentitySession.user_id == user.id, IdentitySession.revoked_at.is_(None)).update({IdentitySession.revoked_at: datetime.now(timezone.utc)})
        db.commit()
    return {"id": user.id, "is_active": user.is_active}


def shop_payload(shop: Shop):
    return {"id": shop.id, "name": shop.name, "public_token": shop.public_token,
        "address": shop.address, "logo_url": shop.logo_url, "is_active": shop.is_active,
        "qr_enabled": shop.qr_enabled, "upi_id": shop.upi_id,
        "tax_bps": shop.tax_bps, "discount_bps": shop.discount_bps}


def owned_shop(db: Session, user: UserAccount, shop_id: int) -> Shop:
    shop = db.scalar(select(Shop).where(Shop.id == shop_id, Shop.owner_user_id == user.id))
    if not shop: raise HTTPException(404, "Shop not found.")
    return shop


def audit_shop_action(db: Session, user: UserAccount, action: str, entity_type: str, entity_id: int | str, detail: str):
    db.add(AuditLog(action=action[:64], entity_type=entity_type[:32], entity_id=str(entity_id)[:64],
        new_value=f"actor:{user.id}|{detail}"[:2000]))


def add_shop_notification(db: Session, shop_id: int, kind: str, title: str, description: str):
    db.add(ShopNotification(shop_id=shop_id, notification_type=kind[:32], title=title[:120], description=description[:300]))


@app.get("/api/shops")
def list_shops(request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db)
    return [shop_payload(s) for s in db.scalars(select(Shop).where(Shop.owner_user_id == user.id).order_by(Shop.id)).all()]


@app.get("/api/shops/pending-approvals")
def pending_shop_approvals(request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db)
    rows = db.execute(select(Bill, Shop.name).join(Shop, Shop.id == Bill.shop_id).where(
        Shop.owner_user_id == user.id, Bill.status == "PENDING_OWNER_APPROVAL")
        .order_by(Bill.created_at.desc()).limit(50)).all()
    return [{"id": bill.id, "shop_id": bill.shop_id, "shop_name": shop_name,
        "bill_id": bill.public_id, "revision": bill.revision, "customer_name": bill.customer_name,
        "total_paise": bill.total_paise, "created_at": bill.created_at}
        for bill, shop_name in rows]


@app.post("/api/shops")
def create_shop(payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db)
    name = " ".join(str(payload.get("name", "")).split())
    if not name or len(name) > 120: raise HTTPException(422, "Enter a shop name up to 120 characters.")
    address = " ".join(str(payload.get("address", "")).split())[:240] or None
    upi_id = str(payload.get("upi_id", "")).strip()
    if upi_id and (len(upi_id) > 120 or re.fullmatch(r"[A-Za-z0-9._-]{2,256}@[A-Za-z0-9.-]{2,64}", upi_id) is None):
        raise HTTPException(422, "Enter a valid UPI ID or leave it blank.")
    shop = Shop(owner_user_id=user.id, name=name, public_token=secrets.token_urlsafe(32), address=address, upi_id=upi_id or None)
    db.add(shop); db.flush(); audit_shop_action(db, user, "created", "shop", shop.id, "shop created"); db.commit(); db.refresh(shop)
    return shop_payload(shop)


@app.patch("/api/shops/{shop_id}")
def update_shop(shop_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); shop = owned_shop(db, user, shop_id)
    if "qr_enabled" in payload:
        if not isinstance(payload["qr_enabled"], bool): raise HTTPException(422, "QR status must be enabled or disabled.")
        shop.qr_enabled = payload["qr_enabled"]
    if "is_active" in payload:
        if not isinstance(payload["is_active"], bool): raise HTTPException(422, "Shop status must be active or inactive.")
        shop.is_active = payload["is_active"]
    if "name" in payload:
        name = " ".join(str(payload["name"]).split())
        if not name or len(name) > 120: raise HTTPException(422, "Enter a shop name up to 120 characters.")
        shop.name = name
    if "address" in payload:
        shop.address = " ".join(str(payload["address"]).split())[:240] or None
    if "upi_id" in payload:
        upi_id = str(payload["upi_id"]).strip()
        if upi_id and (len(upi_id) > 120 or re.fullmatch(r"[A-Za-z0-9._-]{2,256}@[A-Za-z0-9.-]{2,64}", upi_id) is None):
            raise HTTPException(422, "Enter a valid UPI ID or clear the field.")
        shop.upi_id = upi_id or None
    for field, maximum in (("tax_bps", 10000), ("discount_bps", 9999)):
        if field in payload:
            value = payload[field]
            if type(value) is not int or not 0 <= value <= maximum:
                raise HTTPException(422, f"{field} must be a valid percentage in basis points.")
            setattr(shop, field, value)
    if payload.get("remove_logo") is True:
        shop.logo_url = None
    audit_shop_action(db, user, "updated", "shop", shop.id, "shop or QR settings changed")
    db.commit(); db.refresh(shop)
    return shop_payload(shop)


@app.post("/api/shops/{shop_id}/qr/rotate")
def rotate_shop_qr(shop_id: int, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); shop = owned_shop(db, user, shop_id)
    shop.public_token = secrets.token_urlsafe(32); audit_shop_action(db, user, "rotated_qr", "shop", shop.id, "public QR token rotated")
    db.commit(); db.refresh(shop)
    return shop_payload(shop)


@app.get("/api/shops/{shop_id}/qr.svg")
def shop_qr_svg(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); shop = owned_shop(db, user, shop_id)
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
        qr = qrcode.make(f"{origin.rstrip('/')}/shop/{shop.public_token}", image_factory=SvgPathImage, box_size=8, border=4)
        output = io.BytesIO(); qr.save(output)
        return Response(content=output.getvalue(), media_type="image/svg+xml", headers={"Content-Disposition": f'attachment; filename="credx-shop-{shop.id}-qr.svg"', "Cache-Control": "no-store"})
    except ImportError:
        raise HTTPException(503, "QR generation is unavailable until the QR dependency is installed.")


@app.get("/api/shops/{shop_id}/products")
def list_shop_products(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    products = db.scalars(select(Product).where(Product.shop_id == shop_id).order_by(Product.name)).all()
    result = []
    for product in products:
        varieties = db.scalars(select(ProductVariety).where(ProductVariety.product_id == product.id,
            ProductVariety.is_archived.is_(False)).order_by(ProductVariety.id)).all()
        result.append({"id": product.id, "name": product.name, "category_id": product.category_id,
            "description": product.description, "image_url": product.image_url, "is_available": product.is_available,
            "varieties": [{"id": v.id, "label": v.label, "unit": v.unit, "price_paise": v.price_paise,
                "stock_quantity": v.stock_quantity, "is_available": v.is_available} for v in varieties]})
    return result


@app.get("/api/shops/{shop_id}/categories")
def list_shop_categories(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    return [{"id": c.id, "name": c.name, "is_active": c.is_active} for c in db.scalars(
        select(ProductCategory).where(ProductCategory.shop_id == shop_id).order_by(ProductCategory.name)).all()]


@app.post("/api/shops/{shop_id}/categories")
def create_shop_category(shop_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    name = " ".join(str(payload.get("name", "")).split())
    if not name or len(name) > 80: raise HTTPException(422, "Enter a category name up to 80 characters.")
    existing = db.scalar(select(ProductCategory).where(ProductCategory.shop_id == shop_id, func.lower(ProductCategory.name) == name.lower()))
    if existing: raise HTTPException(409, "That category already exists in this shop.")
    category = ProductCategory(shop_id=shop_id, name=name); db.add(category); db.commit(); db.refresh(category)
    return {"id": category.id, "name": category.name, "is_active": category.is_active}


@app.patch("/api/shops/{shop_id}/products/{product_id}")
def update_shop_product(shop_id: int, product_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    product = db.scalar(select(Product).where(Product.shop_id == shop_id, Product.id == product_id))
    if not product: raise HTTPException(404, "Product not found.")
    if "is_available" in payload:
        if not isinstance(payload["is_available"], bool): raise HTTPException(422, "Availability must be true or false.")
        product.is_available = payload["is_available"]
    if "name" in payload:
        name = " ".join(str(payload["name"]).split())
        if not name or len(name) > 120: raise HTTPException(422, "Enter a product name up to 120 characters.")
        product.name = name
    if "description" in payload:
        description = str(payload["description"] or "").strip()
        if len(description) > 500: raise HTTPException(422, "Description must be at most 500 characters.")
        product.description = description or None
    if "category_id" in payload:
        category_id = payload["category_id"]
        if category_id is not None and (type(category_id) is not int or not db.scalar(select(ProductCategory.id).where(
            ProductCategory.id == category_id, ProductCategory.shop_id == shop_id, ProductCategory.is_active.is_(True)))):
            raise HTTPException(422, "Choose a category from this shop.")
        product.category_id = category_id
    if "image_url" in payload:
        image_url = str(payload["image_url"]).strip()
        if image_url and (not image_url.startswith("/media/product-images/") or len(image_url) > 500): raise HTTPException(422, "Choose an image uploaded to this shop.")
        product.image_url = image_url or None
    db.commit(); return {"id": product.id, "name": product.name, "is_available": product.is_available, "image_url": product.image_url}


@app.put("/api/shops/{shop_id}/products/{product_id}/image")
async def upload_product_image(shop_id: int, product_id: int, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    product = db.scalar(select(Product).where(Product.id == product_id, Product.shop_id == shop_id))
    if not product: raise HTTPException(404, "Product not found.")
    if int(request.headers.get("content-length", "0") or 0) > 5 * 1024 * 1024: raise HTTPException(413, "Product images must be 5 MB or smaller.")
    mime = request.headers.get("content-type", "").split(";", 1)[0].lower()
    body = await request.body()
    if not body or len(body) > 5 * 1024 * 1024: raise HTTPException(413, "Product images must be between 1 byte and 5 MB.")
    formats = {"image/jpeg": ("jpg", body.startswith(b"\xff\xd8\xff")),
        "image/png": ("png", body.startswith(b"\x89PNG\r\n\x1a\n")),
        "image/webp": ("webp", len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP")}
    if mime not in formats or not formats[mime][1]: raise HTTPException(415, "Upload a valid JPEG, PNG, or WebP image.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(body)) as image:
            if image.width * image.height > 20_000_000 or getattr(image, "n_frames", 1) != 1: raise HTTPException(413, "Images must be a single frame with at most 20 megapixels.")
            image.load()
            clean = image.convert("RGB" if mime == "image/jpeg" else "RGBA")
            safe_output = io.BytesIO()
            clean.save(safe_output, format={"image/jpeg":"JPEG","image/png":"PNG","image/webp":"WEBP"}[mime], optimize=True)
            body = safe_output.getvalue()
    except HTTPException: raise
    except Exception: raise HTTPException(415, "The uploaded file is not a valid image.")
    filename = f"{secrets.token_hex(24)}.{formats[mime][0]}"
    PRODUCT_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    (PRODUCT_IMAGE_DIR / filename).write_bytes(body)
    product.image_url = f"/media/product-images/{filename}"
    audit_shop_action(db, user, "updated_image", "product", product.id, "product image uploaded")
    db.commit()
    return {"image_url": product.image_url}


@app.put("/api/shops/{shop_id}/logo")
async def upload_shop_logo(shop_id: int, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); shop = owned_shop(db, user, shop_id)
    if int(request.headers.get("content-length", "0") or 0) > 5 * 1024 * 1024: raise HTTPException(413, "Shop logos must be 5 MB or smaller.")
    mime = request.headers.get("content-type", "").split(";", 1)[0].lower(); body = await request.body()
    if not body or len(body) > 5 * 1024 * 1024: raise HTTPException(413, "Shop logos must be between 1 byte and 5 MB.")
    formats = {"image/jpeg": ("jpg", body.startswith(b"\xff\xd8\xff")),
        "image/png": ("png", body.startswith(b"\x89PNG\r\n\x1a\n")),
        "image/webp": ("webp", len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP")}
    if mime not in formats or not formats[mime][1]: raise HTTPException(415, "Upload a valid JPEG, PNG, or WebP image.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(body)) as image:
            if image.width * image.height > 20_000_000 or getattr(image, "n_frames", 1) != 1: raise HTTPException(413, "Images must be a single frame with at most 20 megapixels.")
            image.load(); clean = image.convert("RGB" if mime == "image/jpeg" else "RGBA")
            safe_output = io.BytesIO(); clean.save(safe_output, format={"image/jpeg":"JPEG","image/png":"PNG","image/webp":"WEBP"}[mime], optimize=True)
            body = safe_output.getvalue()
    except HTTPException: raise
    except Exception: raise HTTPException(415, "The uploaded file is not a valid image.")
    filename = f"shop-{shop.id}-{secrets.token_hex(20)}.{formats[mime][0]}"
    PRODUCT_IMAGE_DIR.mkdir(parents=True, exist_ok=True); (PRODUCT_IMAGE_DIR / filename).write_bytes(body)
    shop.logo_url = f"/media/product-images/{filename}"
    audit_shop_action(db, user, "updated_logo", "shop", shop.id, "shop logo uploaded")
    db.commit(); db.refresh(shop)
    return {"logo_url": shop.logo_url}


@app.post("/api/shops/{shop_id}/products/{product_id}/varieties")
def add_product_variety(shop_id: int, product_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    if not db.scalar(select(Product.id).where(Product.id == product_id, Product.shop_id == shop_id)):
        raise HTTPException(404, "Product not found.")
    label = " ".join(str(payload.get("label", "")).split())
    unit = " ".join(str(payload.get("unit", "")).split())
    price, stock = payload.get("price_paise"), payload.get("stock_quantity")
    if not label or len(label) > 80 or not unit or len(unit) > 24 or type(price) is not int or not 0 < price <= 100_000_000:
        raise HTTPException(422, "Enter a label, unit and valid price.")
    if stock is not None and (type(stock) is not int or not 0 <= stock <= 2_000_000_000):
        raise HTTPException(422, "Stock must be a non-negative whole number.")
    active = db.scalars(select(ProductVariety).where(ProductVariety.product_id == product_id,
        ProductVariety.is_archived.is_(False))).all()
    if len(active) >= 30: raise HTTPException(409, "A product can have up to 30 varieties.")
    if any(v.label.casefold() == label.casefold() for v in active):
        raise HTTPException(409, "This variety already exists.")
    variety = ProductVariety(product_id=product_id, public_id=secrets.token_urlsafe(12),
        label=label, unit=unit, price_paise=price, stock_quantity=stock)
    db.add(variety); db.flush()
    audit_shop_action(db, user, "created", "product_variety", variety.id, "variety added")
    db.commit()
    return {"id": variety.id}


@app.post("/api/shops/{shop_id}/products/{product_id}/varieties/{variety_id}/archive")
def archive_product_variety(shop_id: int, product_id: int, variety_id: int, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    variety = db.scalar(select(ProductVariety).join(Product, Product.id == ProductVariety.product_id).where(
        Product.shop_id == shop_id, Product.id == product_id, ProductVariety.id == variety_id))
    if not variety: raise HTTPException(404, "Product variety not found.")
    variety.is_archived = True
    variety.is_available = False
    audit_shop_action(db, user, "archived", "product_variety", variety.id, "variety removed from catalog")
    db.commit()
    return {"id": variety.id, "is_archived": True}


@app.patch("/api/shops/{shop_id}/products/{product_id}/varieties/{variety_id}")
def update_product_variety(shop_id: int, product_id: int, variety_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    variety = db.scalar(select(ProductVariety).join(Product, Product.id == ProductVariety.product_id).where(
        Product.shop_id == shop_id, Product.id == product_id, ProductVariety.id == variety_id))
    if not variety or variety.is_archived: raise HTTPException(404, "Product variety not found.")
    if "price_paise" in payload:
        value = payload["price_paise"]
        if type(value) is not int or not 0 < value <= 100_000_000: raise HTTPException(422, "Enter a valid price in paise.")
        variety.price_paise = value
    if "stock_quantity" in payload:
        value = payload["stock_quantity"]
        if value is not None and (type(value) is not int or not 0 <= value <= 2_000_000_000): raise HTTPException(422, "Stock must be a non-negative whole number or blank for untracked stock.")
        variety.stock_quantity = value
    if "is_available" in payload:
        if not isinstance(payload["is_available"], bool): raise HTTPException(422, "Availability must be true or false.")
        variety.is_available = payload["is_available"]
    audit_shop_action(db, user, "updated", "product_variety", variety.id,
        f"price_paise={variety.price_paise};stock_quantity={variety.stock_quantity};available={variety.is_available}")
    db.commit(); return {"id": variety.id, "price_paise": variety.price_paise,
        "stock_quantity": variety.stock_quantity, "is_available": variety.is_available}


@app.post("/api/shops/{shop_id}/products")
def create_shop_product(shop_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    name = " ".join(str(payload.get("name", "")).split())
    varieties = payload.get("varieties")
    if not name or len(name) > 120: raise HTTPException(422, "Enter a product name up to 120 characters.")
    if not isinstance(varieties, list) or not 1 <= len(varieties) <= 30: raise HTTPException(422, "Add between 1 and 30 varieties.")
    category_id = payload.get("category_id")
    if category_id is not None and not db.scalar(select(ProductCategory.id).where(ProductCategory.id == category_id, ProductCategory.shop_id == shop_id)):
        raise HTTPException(422, "Choose a category from this shop.")
    product = Product(shop_id=shop_id, category_id=category_id, name=name,
        description=str(payload.get("description", "")).strip()[:500] or None)
    db.add(product); db.flush()
    for row in varieties:
        label = " ".join(str(row.get("label", "")).split()); unit = " ".join(str(row.get("unit", "")).split())
        price = row.get("price_paise")
        if not label or len(label) > 80 or not unit or len(unit) > 24 or type(price) is not int or not 0 < price <= 100_000_000:
            db.rollback(); raise HTTPException(422, "Each variety needs a label, unit, and positive price in paise.")
        stock = row.get("stock_quantity")
        if stock is not None and (type(stock) is not int or stock < 0 or stock > 2_000_000_000):
            db.rollback(); raise HTTPException(422, "Stock must be a non-negative whole number.")
        db.add(ProductVariety(product_id=product.id, public_id=secrets.token_urlsafe(12), label=label,
            unit=unit, price_paise=price, stock_quantity=stock))
    audit_shop_action(db, user, "created", "product", product.id, "product and initial variety created")
    db.commit()
    return {"id": product.id, "name": product.name}


@app.get("/api/public/shops/{shop_token}")
def public_shop(shop_token: str, db: Session = Depends(get_db)):
    shop = db.scalar(select(Shop).where(Shop.public_token == shop_token, Shop.is_active.is_(True), Shop.qr_enabled.is_(True)))
    if not shop: raise HTTPException(404, "This shop's billing page is unavailable.")
    categories = db.scalars(select(ProductCategory).where(ProductCategory.shop_id == shop.id, ProductCategory.is_active.is_(True))).all()
    products = db.scalars(select(Product).where(Product.shop_id == shop.id, Product.is_available.is_(True)).order_by(Product.name)).all()
    catalog = []
    for product in products:
        varieties = db.scalars(select(ProductVariety).where(ProductVariety.product_id == product.id,
            ProductVariety.is_available.is_(True), ProductVariety.is_archived.is_(False))).all()
        if varieties:
            catalog.append({"id": product.id, "name": product.name, "category_id": product.category_id,
                "description": product.description, "image_url": product.image_url, "varieties": [{"id": v.id, "label": v.label,
                "unit": v.unit, "price_paise": v.price_paise} for v in varieties]})
    return {"shop": {"name": shop.name, "address": shop.address, "logo_url": shop.logo_url,
        "tax_bps": shop.tax_bps, "discount_bps": shop.discount_bps},
        "categories": [{"id": c.id, "name": c.name} for c in categories], "products": catalog}


def bill_adjustments(subtotal: int, shop: Shop):
    # Round each adjustment to the nearest paisa, with halves rounded up.
    discount = min(max(0, subtotal - 1), (subtotal * shop.discount_bps + 5000) // 10000)
    tax = ((subtotal - discount) * shop.tax_bps + 5000) // 10000
    total = subtotal - discount + tax
    if total > 2_000_000_000: raise HTTPException(422, "Bill total exceeds the supported limit.")
    return {"discount_bps": shop.discount_bps, "tax_bps": shop.tax_bps,
        "discount_paise": discount, "tax_paise": tax, "total_paise": total}


def item_category_name(db: Session, product: Product):
    category = db.get(ProductCategory, product.category_id) if product.category_id else None
    return category.name if category else None


def bill_public_dict(db: Session, bill: Bill):
    items = db.scalars(select(BillItem).where(BillItem.bill_id == bill.id)).all()
    payments = db.scalars(select(PaymentTransaction).where(PaymentTransaction.bill_id == bill.id).order_by(PaymentTransaction.created_at)).all()
    payment = payments[-1] if payments else None
    covered = 0
    for record in payments:
        if record.status in {"PAID", "CREDITED"}: covered += record.amount_paise
        elif record.status == "PARTIALLY_PAID": covered += min(record.amount_paise, max(0, (record.received_paise or 0) - (record.change_paise or 0)))
    payment_out = payment_dict(payment) if payment else None
    if payment_out and payment.method == "UPI":
        shop = db.get(Shop, bill.shop_id); payment_out["upi_id"] = shop.upi_id
        payment_out["upi_url"] = upi_intent(shop, bill, payment.amount_paise)
    return {"bill_id": bill.public_id, "status": bill.status, "revision": bill.revision,
        "subtotal_paise": bill.subtotal_paise, "total_paise": bill.total_paise,
        "discount_bps": bill.discount_bps, "tax_bps": bill.tax_bps,
        "discount_paise": bill.discount_paise, "tax_paise": bill.tax_paise,
        "remaining_paise": max(0, bill.total_paise - covered), "decision_note": bill.decision_note, "payment": payment_out,
        "items": [{"product_name": i.product_name,
        "variety_label": i.variety_label, "unit": i.unit, "quantity": i.quantity,
        "unit_price_paise": i.unit_price_paise, "line_total_paise": i.line_total_paise} for i in items]}


@app.post("/api/public/shops/{shop_token}/bills")
def submit_public_bill(shop_token: str, payload: dict, db: Session = Depends(get_db)):
    shop = db.scalar(select(Shop).where(Shop.public_token == shop_token, Shop.is_active.is_(True), Shop.qr_enabled.is_(True)))
    if not shop: raise HTTPException(404, "This shop's billing page is unavailable.")
    key = str(payload.get("idempotency_key", ""))
    if not 8 <= len(key) <= 64: raise HTTPException(422, "A valid bill request key is required.")
    duplicate = db.scalar(select(Bill).where(Bill.shop_id == shop.id, Bill.idempotency_key == key))
    if duplicate: return bill_public_dict(db, duplicate)
    lines = payload.get("items")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100: raise HTTPException(422, "Choose between 1 and 100 bill items.")
    bill_lines = []; subtotal = 0; seen = set()
    for row in lines:
        if not isinstance(row, dict): raise HTTPException(422, "Choose valid bill items.")
        variety_id, quantity = row.get("variety_id"), row.get("quantity")
        if type(variety_id) is not int or type(quantity) is not int or not 1 <= quantity <= 10000:
            raise HTTPException(422, "Each item needs a valid variety and quantity.")
        if variety_id in seen: raise HTTPException(422, "Each variety may appear only once.")
        seen.add(variety_id)
        found = db.execute(select(Product, ProductVariety).join(ProductVariety, ProductVariety.product_id == Product.id).where(
            Product.id == row.get("product_id"), Product.shop_id == shop.id, Product.is_available.is_(True),
            ProductVariety.id == variety_id, ProductVariety.is_available.is_(True), ProductVariety.is_archived.is_(False))).first()
        if not found: raise HTTPException(422, "A selected product or variety is unavailable.")
        product, variety = found
        if variety.stock_quantity is not None and quantity > variety.stock_quantity:
            raise HTTPException(409, f"Not enough stock is available for {product.name} · {variety.label}.")
        line_total = variety.price_paise * quantity; subtotal += line_total
        if subtotal > 2_000_000_000: raise HTTPException(422, "Bill total exceeds the supported limit.")
        bill_lines.append((product, variety, quantity, line_total))
    customer_phone = str(payload.get("customer_phone", "")).strip().replace(" ", "").replace("-", "")
    if customer_phone.startswith("00"): customer_phone = "+" + customer_phone[2:]
    if customer_phone and re.fullmatch(r"\+?[1-9]\d{9,14}", customer_phone) is None:
        raise HTTPException(422, "Enter a valid customer mobile number or leave it blank.")
    if customer_phone and not customer_phone.startswith("+"): customer_phone = "+" + customer_phone
    bill = Bill(shop_id=shop.id, public_id=secrets.token_urlsafe(32), idempotency_key=key,
        customer_name=" ".join(str(payload.get("customer_name", "")).split())[:120] or None,
        customer_phone=customer_phone or None,
        subtotal_paise=subtotal, **bill_adjustments(subtotal, shop))
    db.add(bill); db.flush()
    for product, variety, quantity, line_total in bill_lines:
        db.add(BillItem(bill_id=bill.id, product_id=product.id, variety_id=variety.id,
            product_name=product.name, category_name=item_category_name(db, product), variety_label=variety.label, unit=variety.unit,
            quantity=quantity, unit_price_paise=variety.price_paise, line_total_paise=line_total))
    add_shop_notification(db, shop.id, "qr_bill", "New QR bill for approval", f"Bill {bill.public_id[:10]} · ₹{subtotal / 100:.2f}")
    db.commit(); db.refresh(bill)
    return bill_public_dict(db, bill)


@app.get("/api/public/bills/{bill_public_id}")
def public_bill_status(bill_public_id: str, db: Session = Depends(get_db)):
    bill = db.scalar(select(Bill).where(Bill.public_id == bill_public_id))
    if not bill: raise HTTPException(404, "Bill not found.")
    return bill_public_dict(db, bill)


@app.post("/api/public/bills/{bill_public_id}/modification")
def resubmit_modified_bill(bill_public_id: str, payload: dict, db: Session = Depends(get_db)):
    bill = db.scalar(select(Bill).where(Bill.public_id == bill_public_id))
    if not bill: raise HTTPException(404, "Bill not found.")
    key = str(payload.get("idempotency_key", ""))
    if not 8 <= len(key) <= 64: raise HTTPException(422, "A valid request key is required.")
    if bill.revision_request_key == key: return bill_public_dict(db, bill)
    if bill.status != "MODIFICATION_REQUESTED": raise HTTPException(409, "This bill is not open for customer changes.")
    lines = payload.get("items")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100: raise HTTPException(422, "Choose between 1 and 100 bill items.")
    verified = []; subtotal = 0; seen = set()
    for row in lines:
        if not isinstance(row, dict): raise HTTPException(422, "Choose valid bill items.")
        product_id, variety_id, quantity = row.get("product_id"), row.get("variety_id"), row.get("quantity")
        if type(product_id) is not int or type(variety_id) is not int or type(quantity) is not int or not 1 <= quantity <= 10000:
            raise HTTPException(422, "Each item needs a valid product, variety, and quantity.")
        if variety_id in seen: raise HTTPException(422, "Each variety may appear only once.")
        seen.add(variety_id)
        found = db.execute(select(Product, ProductVariety).join(ProductVariety, ProductVariety.product_id == Product.id).where(
            Product.id == product_id, Product.shop_id == bill.shop_id, Product.is_available.is_(True),
            ProductVariety.id == variety_id, ProductVariety.is_available.is_(True), ProductVariety.is_archived.is_(False))).first()
        if not found: raise HTTPException(422, "A selected product or variety is unavailable.")
        product, variety = found
        if variety.stock_quantity is not None and quantity > variety.stock_quantity: raise HTTPException(409, f"Not enough stock is available for {product.name} · {variety.label}.")
        line_total = variety.price_paise * quantity; subtotal += line_total
        if subtotal > 2_000_000_000: raise HTTPException(422, "Bill total exceeds the supported limit.")
        verified.append((product, variety, quantity, line_total))
    db.execute(delete(BillItem).where(BillItem.bill_id == bill.id))
    for product, variety, quantity, line_total in verified:
        db.add(BillItem(bill_id=bill.id, product_id=product.id, variety_id=variety.id,
            product_name=product.name, category_name=item_category_name(db, product), variety_label=variety.label, unit=variety.unit,
            quantity=quantity, unit_price_paise=variety.price_paise, line_total_paise=line_total))
    shop = db.get(Shop, bill.shop_id)
    adjustments = bill_adjustments(subtotal, shop)
    for field, value in adjustments.items(): setattr(bill, field, value)
    bill.revision += 1; bill.status = "PENDING_OWNER_APPROVAL"; bill.subtotal_paise = subtotal
    bill.revision_request_key = key
    bill.decision_note = None
    add_shop_notification(db, bill.shop_id, "qr_bill_modified", "Modified QR bill", f"Bill {bill.public_id[:10]} · revision {bill.revision}")
    db.commit(); db.refresh(bill)
    return bill_public_dict(db, bill)


@app.post("/api/public/bills/{bill_public_id}/cancel")
def cancel_public_bill(bill_public_id: str, db: Session = Depends(get_db)):
    bill = db.scalar(select(Bill).where(Bill.public_id == bill_public_id))
    if not bill: raise HTTPException(404, "Bill not found.")
    if bill.status not in {"PENDING_OWNER_APPROVAL", "MODIFICATION_REQUESTED"}:
        raise HTTPException(409, "This bill can no longer be cancelled.")
    bill.status = "CANCELLED"
    add_shop_notification(db, bill.shop_id, "qr_bill_cancelled", "Customer cancelled a bill", f"Bill {bill.public_id[:10]}")
    db.commit(); db.refresh(bill)
    return bill_public_dict(db, bill)


def payment_dict(payment: PaymentTransaction):
    return {"id": payment.id, "bill_id": payment.bill_id, "method": payment.method,
        "status": payment.status, "amount_paise": payment.amount_paise,
        "received_paise": payment.received_paise, "change_paise": payment.change_paise,
        "reference": payment.reference, "decision_note": payment.decision_note, "created_at": payment.created_at}


def upi_intent(shop: Shop, bill: Bill, amount_paise: int):
    if not shop.upi_id: return None
    return "upi://pay?" + urlencode({"pa": shop.upi_id, "pn": shop.name,
        "am": f"{amount_paise / 100:.2f}", "cu": "INR", "tn": f"CredX bill {bill.public_id[:12]}"})


@app.post("/api/public/bills/{bill_public_id}/payments")
def choose_bill_payment(bill_public_id: str, payload: dict, db: Session = Depends(get_db)):
    bill = db.scalar(select(Bill).where(Bill.public_id == bill_public_id))
    if not bill: raise HTTPException(404, "Bill not found.")
    if bill.status != "APPROVED": raise HTTPException(409, "Payment is available after owner approval.")
    method = payload.get("method")
    if method not in {"UPI", "CASH", "UDHAR"}: raise HTTPException(422, "Choose UPI, cash, or udhar.")
    key = str(payload.get("idempotency_key", ""))
    if not 8 <= len(key) <= 64: raise HTTPException(422, "A valid payment request key is required.")
    existing = db.scalar(select(PaymentTransaction).where(PaymentTransaction.bill_id == bill.id, PaymentTransaction.idempotency_key == key))
    if existing:
        shop = db.get(Shop, bill.shop_id)
        return {**payment_dict(existing), "upi_id": shop.upi_id if existing.method == "UPI" else None,
            "upi_url": upi_intent(shop, bill, existing.amount_paise) if existing.method == "UPI" else None,
            "shop_name": shop.name if existing.method == "UPI" else None}
    shop = db.get(Shop, bill.shop_id)
    prior_payments = db.scalars(select(PaymentTransaction).where(PaymentTransaction.bill_id == bill.id).order_by(PaymentTransaction.created_at)).all()
    if any(p.status == "CREDITED" for p in prior_payments): raise HTTPException(409, "This bill has already been added to the customer's credit ledger.")
    pending = next((p for p in reversed(prior_payments) if p.status in {"PENDING_VERIFICATION", "PENDING_OWNER_CONFIRMATION"}), None)
    if pending:
        if pending.method != method: raise HTTPException(409, "A payment is already awaiting shop confirmation.")
        return {**payment_dict(pending), "upi_id": shop.upi_id if method == "UPI" else None,
            "upi_url": upi_intent(shop, bill, pending.amount_paise) if method == "UPI" else None,
            "shop_name": shop.name if method == "UPI" else None}
    paid = 0
    for p in prior_payments:
        if p.status == "PAID":
            paid += p.amount_paise
        elif p.status == "PARTIALLY_PAID":
            paid += min(p.amount_paise, max(0, (p.received_paise or 0) - (p.change_paise or 0)))
    due = bill.total_paise - paid
    if due <= 0: raise HTTPException(409, "This bill is already paid.")
    customer = None
    received = change = None
    reference = " ".join(str(payload.get("reference", "")).split())[:120] or None
    if method == "UPI":
        status = "PENDING_VERIFICATION"
    elif method == "CASH":
        cash = payload.get("cash_received_paise")
        if type(cash) is not int or cash < 0 or cash > 2_000_000_000: raise HTTPException(422, "Enter a valid cash amount in paise.")
        received = cash; change = max(0, cash - due); status = "PENDING_OWNER_CONFIRMATION"
    else:
        name = " ".join(str(payload.get("customer_name", "")).split())
        phone = str(payload.get("customer_phone", "")).strip()
        if payload.get("consent") is not True: raise HTTPException(422, "Customer consent is required to create or use an udhar account.")
        if not name or len(name) > 120 or re.fullmatch(r"\+?[1-9]\d{9,14}", phone) is None:
            raise HTTPException(422, "Enter the customer's name and a valid mobile number.")
        phone = normalize_shop_phone(phone)
        customer = find_shop_customer(db, shop.id, phone)
        if customer:
            customer.consent_at = datetime.now(timezone.utc)
        else:
            customer = ShopCustomer(shop_id=shop.id, name=name, phone=phone, consent_at=datetime.now(timezone.utc)); db.add(customer); db.flush()
        status = "CREDITED"
    payment = PaymentTransaction(shop_id=shop.id, bill_id=bill.id, customer_id=customer.id if customer else None,
        idempotency_key=key, method=method, status=status, amount_paise=due,
        received_paise=received, change_paise=change, reference=reference)
    db.add(payment); db.flush()
    if method == "UDHAR":
        db.add(CreditLedgerEntry(shop_id=shop.id, customer_id=customer.id, bill_id=bill.id,
            payment_id=payment.id, entry_type="charge", amount_paise=due, note=f"Bill {bill.public_id[:12]}"))
    add_shop_notification(db, shop.id, f"qr_payment_{method.lower()}", f"{method} bill payment", f"Bill {bill.public_id[:10]} · ₹{bill.total_paise / 100:.2f} · {status}")
    db.commit(); db.refresh(payment)
    upi_url = upi_intent(shop, bill, payment.amount_paise) if method == "UPI" else None
    return {**payment_dict(payment), "upi_id": shop.upi_id if method == "UPI" else None,
        "upi_url": upi_url, "shop_name": shop.name if method == "UPI" else None}


@app.get("/api/public/bills/{bill_public_id}/upi-qr.svg")
def public_bill_upi_qr(bill_public_id: str, db: Session = Depends(get_db)):
    bill = db.scalar(select(Bill).where(Bill.public_id == bill_public_id, Bill.status == "APPROVED"))
    if not bill: raise HTTPException(404, "Approved bill not found.")
    shop = db.get(Shop, bill.shop_id)
    if not shop or not shop.upi_id: raise HTTPException(404, "UPI is not configured for this shop.")
    payment = db.scalar(select(PaymentTransaction).where(PaymentTransaction.bill_id == bill.id,
        PaymentTransaction.method == "UPI", PaymentTransaction.status == "PENDING_VERIFICATION").order_by(PaymentTransaction.created_at.desc()))
    if not payment: raise HTTPException(404, "No pending UPI payment was found for this bill.")
    upi_url = upi_intent(shop, bill, payment.amount_paise)
    try:
        import qrcode
        from qrcode.image.svg import SvgPathImage
        qr = qrcode.make(upi_url, image_factory=SvgPathImage, box_size=8, border=4)
        output = io.BytesIO(); qr.save(output)
        return Response(content=output.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})
    except ImportError:
        raise HTTPException(503, "QR generation is unavailable until the QR dependency is installed.")


@app.get("/api/shops/{shop_id}/payments")
def list_shop_payments(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    rows = db.scalars(select(PaymentTransaction).where(PaymentTransaction.shop_id == shop_id,
        PaymentTransaction.status.in_(["PENDING_VERIFICATION", "PENDING_OWNER_CONFIRMATION"])).order_by(PaymentTransaction.created_at)).all()
    return [payment_dict(p) for p in rows]


def normalize_shop_phone(value: str):
    phone = str(value).strip().replace(" ", "").replace("-", "")
    if phone.startswith("00"): phone = "+" + phone[2:]
    if re.fullmatch(r"\+?[1-9]\d{9,14}", phone) is None:
        raise HTTPException(422, "Enter a valid mobile number with country code.")
    return phone if phone.startswith("+") else "+" + phone


def customer_phones(customer: ShopCustomer):
    try: previous = json.loads(customer.previous_phones or "[]")
    except (ValueError, TypeError): previous = []
    if not isinstance(previous, list): previous = []
    return {str(p).lstrip("+") for p in [customer.phone, *previous] if p}


def find_shop_customer(db: Session, shop_id: int, phone: str):
    normalized = phone.lstrip("+")
    customers = db.scalars(select(ShopCustomer).where(ShopCustomer.shop_id == shop_id)).all()
    return next((c for c in customers if normalized in customer_phones(c)), None)


@app.post("/api/shops/{shop_id}/credit-customers")
def create_shop_customer(shop_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    name = " ".join(str(payload.get("name", "")).split())
    if not name or len(name) > 120: raise HTTPException(422, "Enter a customer name up to 120 characters.")
    phone = normalize_shop_phone(payload.get("phone", ""))
    if find_shop_customer(db, shop_id, phone): raise HTTPException(409, "A customer with this number already exists.")
    customer = ShopCustomer(shop_id=shop_id, name=name, phone=phone, consent_at=None)
    db.add(customer); db.commit(); db.refresh(customer)
    return {"id": customer.id, "name": customer.name, "phone": customer.phone}


@app.patch("/api/shops/{shop_id}/credit-customers/{customer_id}")
def update_shop_customer(shop_id: int, customer_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    customer = db.scalar(select(ShopCustomer).where(ShopCustomer.id == customer_id, ShopCustomer.shop_id == shop_id))
    if not customer: raise HTTPException(404, "Customer not found.")
    if "name" in payload:
        name = " ".join(str(payload["name"]).split())
        if not name or len(name) > 120: raise HTTPException(422, "Enter a customer name up to 120 characters.")
        customer.name = name
    if "phone" in payload:
        phone = normalize_shop_phone(payload["phone"])
        existing = find_shop_customer(db, shop_id, phone)
        if existing and existing.id != customer.id: raise HTTPException(409, "A customer with this number already exists.")
        previous = customer_phones(customer) - {phone.lstrip("+")}
        customer.previous_phones = json.dumps(sorted(previous))
        customer.phone = phone
    db.commit()
    return {"id": customer.id, "name": customer.name, "phone": customer.phone}


@app.get("/api/shops/{shop_id}/credit-customers")
def list_credit_customers(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    customers = db.scalars(select(ShopCustomer).where(ShopCustomer.shop_id == shop_id).order_by(ShopCustomer.name)).all()
    result = []
    for customer in customers:
        entries = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.shop_id == shop_id,
            CreditLedgerEntry.customer_id == customer.id).order_by(CreditLedgerEntry.created_at.desc())).all()
        outstanding = sum(e.amount_paise if e.entry_type == "charge" else -e.amount_paise for e in entries)
        result.append({"id": customer.id, "name": customer.name, "phone": customer.phone,
            "outstanding_paise": outstanding, "ledger": [{"entry_type": e.entry_type,
            "amount_paise": e.amount_paise, "note": e.note, "created_at": e.created_at} for e in entries]})
    return result


@app.get("/api/shops/{shop_id}/credit-customers/{customer_id}")
def get_credit_customer(shop_id: int, customer_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    customer = db.scalar(select(ShopCustomer).where(ShopCustomer.id == customer_id, ShopCustomer.shop_id == shop_id))
    if not customer: raise HTTPException(404, "Customer not found.")
    entries = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.shop_id == shop_id,
        CreditLedgerEntry.customer_id == customer.id).order_by(CreditLedgerEntry.created_at.desc())).all()
    balance = sum(e.amount_paise if e.entry_type == "charge" else -e.amount_paise for e in entries)
    history = []
    for entry in entries:
        bill = db.get(Bill, entry.bill_id) if entry.bill_id else None
        items = db.scalars(select(BillItem).where(BillItem.bill_id == bill.id)).all() if bill else []
        history.append({"entry_type": entry.entry_type, "amount_paise": entry.amount_paise,
            "created_at": entry.created_at, "note": entry.note,
            "bill_id": bill.public_id if bill else None,
            "items": [{"product_name": i.product_name, "variety_label": i.variety_label,
                "quantity": i.quantity, "unit": i.unit, "line_total_paise": i.line_total_paise} for i in items]})
    phones = customer_phones(customer)
    linked_bills = select(PaymentTransaction.bill_id).where(PaymentTransaction.customer_id == customer.id,
        PaymentTransaction.shop_id == shop_id, PaymentTransaction.bill_id.is_not(None))
    purchases = db.scalars(select(Bill).where(Bill.shop_id == shop_id, or_(
        Bill.customer_phone.in_([*phones, *["+" + p for p in phones]]), Bill.id.in_(linked_bills)))
        .order_by(Bill.created_at.desc()).limit(200)).all()
    purchase_history = []
    for bill in purchases:
        items = db.scalars(select(BillItem).where(BillItem.bill_id == bill.id)).all()
        payments = db.scalars(select(PaymentTransaction).where(PaymentTransaction.bill_id == bill.id).order_by(PaymentTransaction.created_at)).all()
        purchase_history.append({"bill_id": bill.public_id, "status": bill.status, "total_paise": bill.total_paise,
            "created_at": bill.created_at, "items": [{"product_name": i.product_name, "variety_label": i.variety_label,
            "quantity": i.quantity, "unit": i.unit, "line_total_paise": i.line_total_paise} for i in items],
            "payments": [{"method": p.method, "status": p.status, "amount_paise": p.amount_paise,
            "received_paise": p.received_paise, "created_at": p.created_at} for p in payments]})
    return {"id": customer.id, "name": customer.name, "phone": customer.phone,
        "outstanding_paise": balance, "ledger": history, "purchases": purchase_history}


@app.post("/api/shops/{shop_id}/credit-customers/{customer_id}/repayments")
def record_credit_repayment(shop_id: int, customer_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    customer = db.scalar(select(ShopCustomer).where(ShopCustomer.id == customer_id, ShopCustomer.shop_id == shop_id))
    if not customer: raise HTTPException(404, "Customer not found.")
    amount = payload.get("amount_paise"); key = str(payload.get("idempotency_key", ""))
    if type(amount) is not int or amount <= 0 or not 8 <= len(key) <= 64: raise HTTPException(422, "Enter a valid repayment amount and request key.")
    prior = db.scalar(select(PaymentTransaction).where(PaymentTransaction.customer_id == customer.id, PaymentTransaction.idempotency_key == key))
    if prior: return payment_dict(prior)
    entries = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.shop_id == shop_id, CreditLedgerEntry.customer_id == customer.id)).all()
    outstanding = sum(e.amount_paise if e.entry_type == "charge" else -e.amount_paise for e in entries)
    if amount > outstanding: raise HTTPException(409, "Repayment exceeds the customer's outstanding balance.")
    payment = PaymentTransaction(shop_id=shop_id, bill_id=None, customer_id=customer.id,
        idempotency_key=key, method="UDHAR", status="REPAID", amount_paise=amount, received_paise=amount)
    db.add(payment); db.flush()
    db.add(CreditLedgerEntry(shop_id=shop_id, customer_id=customer.id, payment_id=payment.id,
        entry_type="repayment", amount_paise=amount, note="Customer repayment"))
    add_shop_notification(db, shop_id, "credit_repayment", "Udhar repayment received", f"Customer {customer.id} · ₹{amount / 100:.2f}")
    audit_shop_action(db, user, "repayment", "credit_customer", customer.id, f"amount_paise={amount}")
    db.commit(); db.refresh(payment)
    return payment_dict(payment)


@app.get("/api/shops/{shop_id}/analytics")
def shop_analytics(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    today = owner_today(); start = datetime.combine(today, datetime.min.time(), tzinfo=ZoneInfo("Asia/Kolkata"))
    tomorrow = start + timedelta(days=1)
    bills = db.scalars(select(Bill).where(Bill.shop_id == shop_id, Bill.created_at >= start.astimezone(timezone.utc),
        Bill.created_at < tomorrow.astimezone(timezone.utc))).all()
    bill_sales = sum(b.total_paise for b in bills if b.status in {"APPROVED", "PAID", "PARTIALLY_PAID"})
    today_payments = db.scalars(select(PaymentTransaction).where(PaymentTransaction.shop_id == shop_id,
        PaymentTransaction.created_at >= start.astimezone(timezone.utc),
        PaymentTransaction.created_at < tomorrow.astimezone(timezone.utc))).all()
    verified_upi = sum(p.amount_paise for p in today_payments if p.method == "UPI" and p.status == "PAID")
    pending_upi = sum(p.amount_paise for p in today_payments if p.method == "UPI" and p.status == "PENDING_VERIFICATION")
    cash_received = sum((p.received_paise or 0) for p in today_payments if p.method == "CASH" and p.status in {"PAID", "PARTIALLY_PAID"})
    cash_change = sum((p.change_paise or 0) for p in today_payments if p.method == "CASH" and p.status in {"PAID", "PARTIALLY_PAID"})
    ledger = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.shop_id == shop_id)).all()
    today_credit = sum(e.amount_paise for e in ledger if e.entry_type == "charge" and start <= (e.created_at if e.created_at.tzinfo else e.created_at.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata")) < tomorrow)
    today_repayments = sum(e.amount_paise for e in ledger if e.entry_type == "repayment" and start <= (e.created_at if e.created_at.tzinfo else e.created_at.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata")) < tomorrow)
    outstanding = sum(e.amount_paise if e.entry_type == "charge" else -e.amount_paise for e in ledger)
    best_rows = db.execute(select(BillItem.product_name, func.sum(BillItem.quantity).label("qty"),
        func.sum(BillItem.line_total_paise).label("sales")).join(Bill, Bill.id == BillItem.bill_id).where(
        Bill.shop_id == shop_id, Bill.status.in_(["APPROVED", "PAID", "PARTIALLY_PAID"])).group_by(BillItem.product_name).order_by(func.sum(BillItem.quantity).desc()).limit(5)).all()
    weekly = []
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo("Asia/Kolkata")); day_end = day_start + timedelta(days=1)
        amount = db.scalar(select(func.coalesce(func.sum(Bill.total_paise), 0)).where(Bill.shop_id == shop_id,
            Bill.status.in_(["APPROVED", "PAID", "PARTIALLY_PAID"]), Bill.created_at >= day_start.astimezone(timezone.utc),
            Bill.created_at < day_end.astimezone(timezone.utc))) or 0
        weekly.append({"date": day.isoformat(), "sales_paise": int(amount)})
    month_start = today.replace(day=1)
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    monthly = []
    for offset in range((next_month - month_start).days):
        day = month_start + timedelta(days=offset)
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo("Asia/Kolkata")); day_end = day_start + timedelta(days=1)
        amount = db.scalar(select(func.coalesce(func.sum(Bill.total_paise), 0)).where(Bill.shop_id == shop_id,
            Bill.status.in_(["APPROVED", "PAID", "PARTIALLY_PAID"]), Bill.created_at >= day_start.astimezone(timezone.utc),
            Bill.created_at < day_end.astimezone(timezone.utc))) or 0
        monthly.append({"date": day.isoformat(), "sales_paise": int(amount)})
    payment_distribution = {}
    for method in ("UPI", "CASH", "UDHAR"):
        payment_distribution[method] = sum(
            min(p.amount_paise, max(0, (p.received_paise or 0) - (p.change_paise or 0)))
            if p.status == "PARTIALLY_PAID" else p.amount_paise
            for p in today_payments if p.method == method and p.status in {"PAID", "PARTIALLY_PAID", "CREDITED"})
    hourly = [{"hour": hour, "sales_paise": 0} for hour in range(24)]
    for bill in bills:
        if bill.status not in {"APPROVED", "PAID", "PARTIALLY_PAID"}: continue
        stamp = bill.created_at if bill.created_at.tzinfo else bill.created_at.replace(tzinfo=timezone.utc)
        hourly[stamp.astimezone(ZoneInfo("Asia/Kolkata")).hour]["sales_paise"] += bill.total_paise
    return {"date": today.isoformat(), "sales_paise": bill_sales,
        "transactions_today": len(bills), "verified_upi_paise": verified_upi,
        "pending_upi_paise": pending_upi, "cash_received_paise": cash_received,
        "cash_change_paise": cash_change, "net_cash_paise": cash_received - cash_change,
        "udhar_generated_paise": today_credit, "credit_repayments_paise": today_repayments,
        "outstanding_credit_paise": outstanding, "pending_approvals": db.scalar(select(func.count(Bill.id)).where(Bill.shop_id == shop_id, Bill.status == "PENDING_OWNER_APPROVAL")) or 0,
        "pending_payment_verification": db.scalar(select(func.count(PaymentTransaction.id)).where(PaymentTransaction.shop_id == shop_id, PaymentTransaction.status.in_(["PENDING_VERIFICATION", "PENDING_OWNER_CONFIRMATION"]))) or 0,
        "hourly_sales": hourly, "weekly_sales": weekly, "monthly_sales": monthly, "payment_distribution": payment_distribution,
        "best_sellers": [{"name": row.product_name, "quantity": row.qty, "sales_paise": row.sales} for row in best_rows]}


@app.get("/api/shops/{shop_id}/analytics/breakdown")
def shop_sales_breakdown(shop_id: int, request: Request, start: date | None = None, end: date | None = None, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    end = end or owner_today()
    start = start or end.replace(day=1)
    if start > end or (end - start).days > 365 or end == date.max:
        raise HTTPException(422, "Choose a date range of up to 366 days.")
    zone = ZoneInfo("Asia/Kolkata")
    lower = datetime.combine(start, datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)
    upper = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=zone).astimezone(timezone.utc)
    filters = (Bill.shop_id == shop_id, Bill.status.in_(["APPROVED", "PAID", "PARTIALLY_PAID"]),
        Bill.created_at >= lower, Bill.created_at < upper)
    bills = db.scalars(select(Bill).where(*filters)).all()
    months = {}
    for bill in bills:
        stamp = bill.created_at
        if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
        month = stamp.astimezone(zone).strftime("%Y-%m")
        row = months.setdefault(month, {"month": month, "bills": 0, "subtotal_paise": 0,
            "discount_paise": 0, "tax_paise": 0, "total_paise": 0})
        row["bills"] += 1
        for field in ("subtotal_paise", "discount_paise", "tax_paise", "total_paise"):
            row[field] += getattr(bill, field)
    category_rows = db.execute(select(BillItem.category_name, func.sum(BillItem.quantity).label("quantity"),
        func.sum(BillItem.line_total_paise).label("sales")).join(Bill, Bill.id == BillItem.bill_id)
        .where(*filters).group_by(BillItem.category_name).order_by(func.sum(BillItem.line_total_paise).desc())).all()
    fields = ("subtotal_paise", "discount_paise", "tax_paise", "total_paise")
    return {"start": start.isoformat(), "end": end.isoformat(), "bills": len(bills),
        **{field: sum(getattr(bill, field) for bill in bills) for field in fields},
        "months": [months[key] for key in sorted(months)],
        "categories": [{"name": row.category_name or "Uncategorized or older bills",
            "quantity": int(row.quantity), "gross_paise": int(row.sales)} for row in category_rows]}


@app.post("/api/shops/{shop_id}/payments/{payment_id}/decision")
def decide_payment(shop_id: int, payment_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    payment = db.scalar(select(PaymentTransaction).where(PaymentTransaction.id == payment_id, PaymentTransaction.shop_id == shop_id))
    if not payment: raise HTTPException(404, "Payment not found.")
    if payment.status not in {"PENDING_VERIFICATION", "PENDING_OWNER_CONFIRMATION"}: raise HTTPException(409, "This payment is no longer awaiting review.")
    decision = payload.get("decision")
    if decision not in {"verify", "reject", "confirm_cash", "reject_cash"}: raise HTTPException(422, "Choose a valid payment decision.")
    if decision in {"verify", "reject"} and payment.method != "UPI": raise HTTPException(409, "This is not a UPI payment.")
    if decision in {"confirm_cash", "reject_cash"} and payment.method != "CASH": raise HTTPException(409, "This is not a cash payment.")
    note = " ".join(str(payload.get("note", "")).split())[:300]
    if decision in {"reject", "reject_cash"} and not note: raise HTTPException(422, "Add a reason for rejecting this payment.")
    if decision in {"verify", "confirm_cash"}:
        payment.status = "PAID" if payment.method == "UPI" or (payment.received_paise or 0) >= payment.amount_paise else "PARTIALLY_PAID"
        payment.decision_note = None
    else:
        payment.status = "REJECTED"; payment.decision_note = note
    audit_shop_action(db, user, decision, "payment", payment.id,
        f"method={payment.method};status={payment.status};amount_paise={payment.amount_paise}")
    db.commit(); db.refresh(payment)
    return payment_dict(payment)


@app.get("/api/shops/{shop_id}/bills")
def list_shop_bills(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    bills = db.scalars(select(Bill).where(Bill.shop_id == shop_id).order_by(Bill.created_at.desc()).limit(100)).all()
    return [{**bill_public_dict(db, b), "id": b.id, "customer_name": b.customer_name,
        "customer_phone": b.customer_phone, "created_at": b.created_at} for b in bills]


@app.get("/api/shops/{shop_id}/notifications")
def list_shop_notifications(shop_id: int, request: Request, db: Session = Depends(get_db)):
    user = identity_user(request, db); owned_shop(db, user, shop_id)
    rows = db.scalars(select(ShopNotification).where(ShopNotification.shop_id == shop_id).order_by(ShopNotification.created_at.desc()).limit(100)).all()
    return [{"id": n.id, "type": n.notification_type, "title": n.title, "description": n.description,
        "is_read": n.is_read, "created_at": n.created_at} for n in rows]


@app.post("/api/shops/{shop_id}/notifications/{notification_id}/reviewed")
def review_shop_notification(shop_id: int, notification_id: int, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    row = db.scalar(select(ShopNotification).where(ShopNotification.shop_id == shop_id, ShopNotification.id == notification_id))
    if not row: raise HTTPException(404, "Notification not found.")
    row.is_read = True; db.commit()
    return {"status": "reviewed"}


@app.post("/api/shops/{shop_id}/bills/{bill_id}/decision")
def decide_shop_bill(shop_id: int, bill_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    check_identity_request(request); user = identity_user(request, db); owned_shop(db, user, shop_id)
    bill = db.scalar(select(Bill).where(Bill.id == bill_id, Bill.shop_id == shop_id))
    if not bill: raise HTTPException(404, "Bill not found.")
    if bill.status != "PENDING_OWNER_APPROVAL": raise HTTPException(409, "This bill is no longer awaiting approval.")
    decision = payload.get("decision")
    if decision not in {"approve", "reject", "request_modification"}: raise HTTPException(422, "Choose a valid bill decision.")
    note = " ".join(str(payload.get("note", "")).split())[:300]
    if decision != "approve" and not note: raise HTTPException(422, "Add a reason for rejecting or requesting a bill change.")
    if decision == "approve":
        lines = db.scalars(select(BillItem).where(BillItem.bill_id == bill.id)).all()
        for line in lines:
            variety = db.get(ProductVariety, line.variety_id)
            if variety and variety.stock_quantity is not None:
                changed = db.execute(update(ProductVariety).where(ProductVariety.id == variety.id,
                    ProductVariety.stock_quantity >= line.quantity).values(stock_quantity=ProductVariety.stock_quantity - line.quantity))
                if changed.rowcount != 1:
                    db.rollback(); raise HTTPException(409, f"Stock changed; {line.product_name} · {line.variety_label} cannot be approved at this quantity.")
    bill.status = {"approve": "APPROVED", "reject": "REJECTED", "request_modification": "MODIFICATION_REQUESTED"}[decision]
    bill.decision_note = note or None
    audit_shop_action(db, user, decision, "bill", bill.id,
        f"status={bill.status};revision={bill.revision};total_paise={bill.total_paise}")
    db.commit(); db.refresh(bill)
    return bill_public_dict(db, bill)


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
    if payload.transaction_type == "received" and not payload.allow_credit:
        outstanding = balances(db, c.id)["balance"]
        if payload.amount > outstanding:
            raise HTTPException(409, "The received amount is higher than this customer's outstanding balance. Confirm credit to record it.")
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
    return StreamingResponse(iter([stream.getvalue()]), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=credx-transactions.csv"})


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
    output = io.BytesIO(); doc = SimpleDocTemplate(output, pagesize=landscape(A4), title="CREDX Khata transaction report", rightMargin=28, leftMargin=28, topMargin=28, bottomMargin=28)
    styles = getSampleStyleSheet(); story = [Paragraph("CREDX · Transaction report", styles["Title"]), Paragraph(f"Period: {start or 'All dates'} – {end or 'Today'} · Generated {owner_today().isoformat()}", styles["Normal"]), Spacer(1, 14)]
    data = [["Date", "Customer", "Mobile", "Type", "Amount (INR)", "Reason", "Method", "Status"]]
    for t, c in db.execute(q).all():
        data.append([t.transaction_date.isoformat(), c.name[:28], t.mobile_snapshot, t.transaction_type.title(), f"{t.amount:.2f}", t.reason[:50], t.payment_method or "—", "Reversed" if t.is_reversed else "Valid"])
    table = Table(data, repeatRows=1, colWidths=[60, 90, 95, 55, 70, 180, 70, 55])
    table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#172B4D")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"), ("FONTSIZE", (0,0), (-1,-1), 8), ("GRID", (0,0), (-1,-1), .35, colors.HexColor("#DCE3EC")), ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#F5F8FB")]), ("VALIGN", (0,0), (-1,-1), "MIDDLE"), ("LEFTPADDING", (0,0), (-1,-1), 5), ("RIGHTPADDING", (0,0), (-1,-1), 5), ("TOPPADDING", (0,0), (-1,-1), 6), ("BOTTOMPADDING", (0,0), (-1,-1), 6)]))
    story.append(table); doc.build(story); output.seek(0)
    return StreamingResponse(output, media_type="application/pdf", headers={"Content-Disposition": "attachment; filename=credx-transactions.pdf"})
