"""Consola del dueno del software (admin) y de sus agentes: aprobaciones, restaurantes, usuarios, pagos, comprobantes, planes y sistema."""
import collections, csv, io, json, os, re, secrets, shutil, tempfile, unicodedata, zipfile
from datetime import datetime, timedelta
from pathlib import Path
import jwt, segno
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import text, update
from sqlmodel import Session, select, func, SQLModel
from starlette.background import BackgroundTask
from . import billing, storage, twofa, mailer, backup as bk
from .db import engine, get_db
from .models import (Restaurant, User, Category, Item, OptionGroup, Option, DiningTable, Order, OrderLine, BusinessDay, Expense, TableAlert,
                     Invoice, WeeklyMenuItem, Plan, SubPayment, PlatformLog, PlatformAccount, PaymentProof, Setting, Org, now)
from .security import SECRET, hp, vp, pw_mark, weak_password, temp_password, limit, check_lock, failed, client_ip, csv_safe, make_token

router = APIRouter()
EMAIL = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
DEFAULT_ADMIN = "burhanarshad707@gmail.com"
# Huella (no la contrasena) de la clave temporal inicial; el sistema obliga a cambiarla en el primer acceso.
DEFAULT_ADMIN_HASH = "73d9b42088cbf204$4546b804476cfca3002fb9d139105d69eaf20c50b96c3befe8b7aa0889571aee9821d8ef7f8dfc6868691e05872e7433d0f07adb4798fa9dcdaa258c09e2826c"
send_mail = None  # lo asigna main.py

def ensure_admin(db):
    if db.exec(select(PlatformAccount).where(PlatformAccount.role == "admin")).first(): return
    email = os.getenv("ADMIN_EMAIL", DEFAULT_ADMIN).strip().lower()
    pw = os.getenv("ADMIN_PASSWORD", "")
    if pw and len(pw) < 12: raise RuntimeError("ADMIN_PASSWORD debe tener 12 caracteres o mas")
    db.add(PlatformAccount(email=email, name="Software admin", role="admin", password_hash=hp(pw) if pw else DEFAULT_ADMIN_HASH, must_change_password=1)); db.commit()

# ---------------------------------------------------------------- restaurantes: alta comun
def email_taken(db, email):
    return bool(db.exec(select(User).where(func.lower(User.username) == email)).first()
                or db.exec(select(PlatformAccount).where(PlatformAccount.email == email)).first())
def new_restaurant(db, name, email, password_hash, tables, agent_id=None, contact="", phone="", city="", currency="USD", timezone="UTC", language="en"):
    from . import langs
    if language not in langs.ready_codes(): raise HTTPException(422, "language")
    """Crea un restaurante SIEMPRE pendiente de aprobacion."""
    email = email.strip().lower()
    if email_taken(db, email): raise HTTPException(409, "Este email ya tiene una cuenta")
    if currency not in CURRENCIES: raise HTTPException(422, "currency")
    try: ZoneInfo(timezone)
    except Exception: raise HTTPException(422, "timezone")
    base = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()).strip("-")[:30] or "restaurante"
    slug, n = base, 1
    while db.exec(select(Restaurant).where(Restaurant.slug == slug)).first(): n += 1; slug = f"{base}-{n}"
    tp = billing.plan_of(db, "trial")
    r = Restaurant(slug=slug, name=name.strip(), plan="trial", status="pending", created_at=now(), agent_id=agent_id,
                   contact_name=contact.strip(), phone=phone.strip(), city=city.strip(), billing_email=email, currency=currency, timezone=timezone, language=language)
    if tp: billing.apply_plan(r, tp)
    db.add(r); db.commit(); db.refresh(r)
    db.add(User(restaurant_id=r.id, username=email, password_hash=password_hash, role="owner"))
    for t in range(1, min(tables, r.max_tables) + 1): db.add(DiningTable(restaurant_id=r.id, number=t))
    db.commit(); return r

# ---------------------------------------------------------------- sesiones de admin / agente
def account_token(a): return jwt.encode({"pa": a.id, "pv": pw_mark(a), "exp": datetime.utcnow() + timedelta(hours=8)}, SECRET, algorithm="HS256")
def account(request: Request, db=Depends(get_db)):
    limit(request, "platform", 600)
    try: p = jwt.decode(request.headers.get("authorization", "")[7:], SECRET, algorithms=["HS256"])
    except Exception: raise HTTPException(401, "auth")
    a = db.get(PlatformAccount, p.get("pa") or 0)
    if not a or not a.active or p.get("pv") != pw_mark(a): raise HTTPException(401, "auth")
    return a
def need_role(role):
    def dep(a=Depends(account)):
        if a.role != role: raise HTTPException(403, "forbidden")
        if a.must_change_password: raise HTTPException(403, "change_password")
        return a
    return dep
admin, agent = need_role("admin"), need_role("agent")

def use_recovery(u, code):
    hs = json.loads(u.recovery_hashes or "[]"); h = twofa.hash_code(code)
    if h in hs: hs.remove(h); u.recovery_hashes = json.dumps(hs); return True
    return False
def account_login(db, request, a, password, code):
    """a puede ser None. Devuelve la sesion o lanza 401/429."""
    key = f"pa:{a.id}"; check_lock(request, key)
    if not a.active or not vp(password, a.password_hash):
        failed(request, key); billing.log(db, "login_failed", None, f"{a.email} ip={client_ip(request)}"); raise HTTPException(401, "Usuario o contrasena incorrectos")
    if a.totp_enabled:
        if not code.strip(): raise HTTPException(401, "2fa_required")
        if not (twofa.totp_ok(a, code) or use_recovery(a, code)): failed(request, key); raise HTTPException(401, "2fa_invalid")
    a.last_login = now(); db.add(a); db.commit(); billing.log(db, "login", None, f"{a.email} ip={client_ip(request)}")
    return {"kind": "platform", "token": account_token(a), "role": a.role, "url": "/platform" if a.role == "admin" else "/agent", "must_change": bool(a.must_change_password)}
def find_account(db, email): return db.exec(select(PlatformAccount).where(PlatformAccount.email == email.strip().lower())).first()

class PlatLogin(BaseModel): email: str = Field(max_length=130); password: str = Field(max_length=100); code: str = Field("", max_length=20)
@router.post("/api/platform/login")
def platform_login(b: PlatLogin, request: Request, db=Depends(get_db)):
    limit(request, "platlogin", 15)
    a = find_account(db, b.email)
    if not a: vp(b.password, DEFAULT_ADMIN_HASH); raise HTTPException(401, "Usuario o contrasena incorrectos")
    return account_login(db, request, a, b.password, b.code)

class NewPw(BaseModel): password: str = Field(max_length=100); new: str = Field(min_length=10, max_length=100)
class CodeIn(BaseModel): code: str = Field(max_length=20)
class DisableIn(BaseModel): password: str = Field(max_length=100); code: str = Field(max_length=20)
@router.get("/api/account/me")
def account_me(a=Depends(account)): return {"email": a.email, "name": a.name, "role": a.role, "must_change": bool(a.must_change_password), "totp_enabled": bool(a.totp_enabled), "code": a.code, "commission_pct": a.commission_pct}
@router.post("/api/account/password")
def account_password(b: NewPw, request: Request, a=Depends(account), db=Depends(get_db)):
    check_lock(request, f"pa:{a.id}")
    if not vp(b.password, a.password_hash): failed(request, f"pa:{a.id}"); raise HTTPException(422, "Contrasena actual incorrecta")
    if len(b.new) < (12 if a.role == "admin" else 10): raise HTTPException(422, "La nueva contrasena es demasiado corta")
    if b.new == b.password: raise HTTPException(422, "La nueva contrasena debe ser distinta")
    a.password_hash = hp(b.new); a.must_change_password = 0; db.add(a); db.commit(); db.refresh(a); billing.log(db, "password_changed", None, a.email)
    return {"token": account_token(a)}
@router.post("/api/account/2fa/setup")
def account_2fa_setup(a=Depends(account), db=Depends(get_db)):
    if a.totp_enabled: raise HTTPException(409, "Ya activado")
    a.totp_secret = twofa.new_secret(); db.add(a); db.commit(); link = twofa.uri(a.totp_secret, a.email); b = io.BytesIO()
    segno.make(link, error="m").save(b, kind="svg", scale=6, border=4, xmldecl=False, dark="#000000", light="#ffffff")
    return {"secret": a.totp_secret, "qr_svg": b.getvalue().decode()}
@router.post("/api/account/2fa/enable")
def account_2fa_enable(b: CodeIn, a=Depends(account), db=Depends(get_db)):
    if a.totp_enabled or not a.totp_secret: raise HTTPException(409, "Primero genera el codigo QR")
    if not twofa.totp_ok(a, b.code): raise HTTPException(422, "Codigo incorrecto")
    codes = twofa.new_recovery(); a.totp_enabled = 1; a.recovery_hashes = json.dumps([twofa.hash_code(c) for c in codes]); db.add(a); db.commit(); return {"recovery_codes": codes}
@router.post("/api/account/2fa/disable")
def account_2fa_disable(b: DisableIn, request: Request, a=Depends(account), db=Depends(get_db)):
    check_lock(request, f"pa:{a.id}")
    if not a.totp_enabled: raise HTTPException(409, "No esta activado")
    if not vp(b.password, a.password_hash) or not (twofa.totp_ok(a, b.code) or use_recovery(a, b.code)): failed(request, f"pa:{a.id}"); raise HTTPException(422, "Datos incorrectos")
    a.totp_enabled = 0; a.totp_secret = ""; a.recovery_hashes = ""; db.add(a); db.commit(); return {"ok": True}

# ---------------------------------------------------------------- comprobantes de pago (comun)
class ProofMeta:
    def __init__(self, amount_cents: int = Query(0, ge=0, le=100_000_000), method: str = Query("bank", pattern="^(bank|cash|card|wallet|online|other)$"),
                 months: int = Query(1, ge=0, le=36), reference: str = Query("", max_length=100), note: str = Query("", max_length=200), file_name: str = Query("", max_length=120)):
        self.amount_cents, self.method, self.months, self.reference, self.note, self.file_name = amount_cents, method, months, reference, note, file_name
def add_proof(db, r, data, m, who, role, **extra):
    if len(db.exec(select(PaymentProof).where(PaymentProof.restaurant_id == r.id, PaymentProof.status == "pending")).all()) >= 10 and "status" not in extra:
        raise HTTPException(429, "Ya hay muchos comprobantes pendientes de revisar")
    name, ctype = storage.save_proof(r.id, data)
    p = PaymentProof(restaurant_id=r.id, uploaded_by=who, uploader_role=role, amount_cents=m.amount_cents, method=m.method, months=m.months,
                     reference=m.reference, note=m.note, file=name, file_name=m.file_name or name, content_type=ctype, size=len(data), **extra)
    db.add(p); db.commit(); db.refresh(p); billing.log(db, "proof_uploaded", r.id, f"by {who} ({role}) #{p.id}"); return p
def proof_dict(p, names=None):
    return {"id": p.id, "restaurant_id": p.restaurant_id, "restaurant": (names or {}).get(p.restaurant_id, ""), "by": p.uploaded_by, "by_role": p.uploader_role,
            "amount_cents": p.amount_cents, "method": p.method, "months": p.months, "reference": p.reference, "note": p.note, "file_name": p.file_name,
            "type": p.content_type, "status": p.status, "at": p.created_at.isoformat(), "review_note": p.review_note, "payment_id": p.payment_id}
async def body_bytes(request: Request): return await request.body()

# ---------------------------------------------------------------- admin: restaurantes
def plan_dict(p, full=False):
    d = {"code": p.code, "name": p.name, "description": p.description, "price_month_cents": p.price_month_cents, "price_year_cents": p.price_year_cents, "trial_days": p.trial_days, "max_tables": p.max_tables, "max_staff": p.max_staff,
         "features": {f: bool(json.loads(p.features_json or "{}").get(f, True)) for f in billing.FEATURES}}
    if full: d.update({"active": bool(p.active), "public": bool(p.public), "sort": p.sort, "pay_link_month": p.pay_link_month, "pay_link_year": p.pay_link_year})
    return d
def owner_of(db, rid): return db.exec(select(User).where(User.restaurant_id == rid, User.role == "owner").order_by(User.id)).first()
def get_rest(db, rid):
    r = db.get(Restaurant, rid)
    if not r: raise HTTPException(404)
    return r
def count(db, M, *w): return db.exec(select(func.count(M.id)).where(*w)).one()
def plat_row(db, r):
    ow = owner_of(db, r.id); p = billing.plan_of(db, r.plan); ag = db.get(PlatformAccount, r.agent_id) if r.agent_id else None
    last = db.exec(select(func.max(Order.created_at)).where(Order.restaurant_id == r.id)).one()
    return {"id": r.id, "slug": r.slug, "name": r.name, "plan": r.plan, "plan_name": p.name if p else r.plan, "status": r.status, "effective": billing.effective_status(r),
            "valid_until": r.valid_until.date().isoformat() if r.valid_until else "", "days_left": (r.valid_until.date() - now().date()).days if r.valid_until else None,
            "cycle": r.billing_cycle, "discount_pct": r.discount_pct, "max_tables": r.max_tables, "max_staff": r.max_staff, "billing_email": r.billing_email, "notes": r.notes,
            "contact_name": r.contact_name, "phone": r.phone, "city": r.city, "agent_id": r.agent_id, "agent": ag.name if ag else "",
            "owner": ow.username if ow else "", "orders": count(db, Order, Order.restaurant_id == r.id), "last_order": last.isoformat() if last else "",
            "active": billing.is_active(r), "mrr_cents": billing.mrr_cents(db, r), "cancel": bool(r.cancel_at_period_end),
            "tables": count(db, DiningTable, DiningTable.restaurant_id == r.id), "staff": count(db, User, User.restaurant_id == r.id, User.role != "owner"),
            "created": r.created_at.isoformat() if r.created_at else "", "currency": r.currency, "timezone": r.timezone, "language": r.language,
            "branch_of": (db.get(Restaurant, r.branch_of).name if r.branch_of and db.get(Restaurant, r.branch_of) else "")}
def user_dict(u, r=None):
    return {"id": u.id, "username": u.username, "login_id": u.username if u.role == "owner" and "@" in u.username else f"{u.username}@{r.slug}" if r else u.username,
            "role": u.role, "totp": bool(u.totp_enabled), "last_login": u.last_login.isoformat() if u.last_login else "", "restaurant_id": u.restaurant_id,
            "restaurant": r.name if r else ""}

@router.get("/api/platform/restaurants", dependencies=[Depends(admin)])
def plat_list(db=Depends(get_db)): return [plat_row(db, r) for r in db.exec(select(Restaurant).order_by(Restaurant.id)).all()]

@router.get("/api/platform/restaurants/{rid}", dependencies=[Depends(admin)])
def plat_detail(rid: int, db=Depends(get_db)):
    r = get_rest(db, rid); since30 = now() - timedelta(days=30)
    recent = db.exec(select(Order).where(Order.restaurant_id == rid, Order.created_at >= since30, Order.status != "cancelled")).all()
    usage = {"categories": count(db, Category, Category.restaurant_id == rid), "dishes": count(db, Item, Item.restaurant_id == rid),
             "dishes_with_3d_model": count(db, Item, Item.restaurant_id == rid, Item.model != None),  # noqa: E711
             "tables": count(db, DiningTable, DiningTable.restaurant_id == rid), "orders_last_30_days": len(recent), "sales_last_30_days_cents": sum(o.total_cents for o in recent),
             "invoices_issued": count(db, Invoice, Invoice.restaurant_id == rid), "table_calls": count(db, TableAlert, TableAlert.restaurant_id == rid),
             "days_closed": count(db, BusinessDay, BusinessDay.restaurant_id == rid, BusinessDay.closed_at != None),  # noqa: E711
             "weekly_menu_on": bool(r.weekly_menu), "storage_bytes": storage.dir_size(storage.uploads_dir() / str(rid))}
    users = [user_dict(u, r) for u in db.exec(select(User).where(User.restaurant_id == rid).order_by(User.id))]
    pays = [p for p in pay_rows(db, "") if p["restaurant_id"] == rid]
    proofs = [proof_dict(p) for p in db.exec(select(PaymentProof).where(PaymentProof.restaurant_id == rid).order_by(PaymentProof.id.desc()))]
    return {**plat_row(db, r), "features": billing.features(db, r), "usage": usage, "users": users, "payments": pays, "proofs": proofs}

class CreateIn(BaseModel):
    restaurant_name: str = Field(min_length=2, max_length=60); email: str = Field(pattern=EMAIL, max_length=120)
    contact_name: str = Field("", max_length=60); phone: str = Field("", max_length=30); city: str = Field("", max_length=60); tables: int = Field(10, ge=0, le=50)
    currency: str = Field("USD", pattern="^[A-Z]{3}$"); timezone: str = Field("UTC", max_length=60); language: str = Field("en", pattern="^[a-z]{2}$")
class AdminCreateIn(CreateIn): plan: str = Field("trial", max_length=20); trial_days: int = Field(30, ge=0, le=365); months: int = Field(0, ge=0, le=36); agent_id: int | None = None
class ApproveIn(BaseModel): plan: str = Field("trial", max_length=20); trial_days: int = Field(30, ge=0, le=365); months: int = Field(0, ge=0, le=36)
class ReasonIn(BaseModel): reason: str = Field("", max_length=200)

def approve(db, r, b):
    p = billing.plan_of(db, b.plan)
    if not p: raise HTTPException(422, "Plan desconocido")
    if not b.trial_days and not b.months: raise HTTPException(422, "Indica dias de prueba o meses")
    paid = r.valid_until if r.valid_until and r.valid_until > now() else None  # pago registrado antes de aprobar
    if not paid: billing.apply_plan(r, p)
    until = billing.add_months(now(), b.months) if b.months else now() + timedelta(days=b.trial_days)
    r.status = "active" if b.months or paid else "trial"
    r.valid_until = max(paid, until) if paid and b.months else paid or until  # lo ya pagado no se pisa con una prueba
    r.approved_at = now(); db.add(r)
    ow, temp = owner_of(db, r.id), None
    if ow and ow.password_hash.startswith("!"):  # alta hecha por un agente o por el admin: aun sin contrasena
        temp = temp_password(); ow.password_hash = hp(temp); db.add(ow)
    db.commit(); billing.log(db, "approve", r.id, f"{p.code} trial={b.trial_days} months={b.months}")
    emailed = False
    if ow and "@" in ow.username and mailer.configured():
        try:
            send_mail(ow.username, f"{r.name}: cuenta activada / account approved", f"Tu cuenta ya esta activa. Entra en {os.getenv('PUBLIC_URL', '')} con tu email.\n\nYour account is now active. Sign in with your email.", None, ""); emailed = True
        except Exception: pass
    return {"slug": r.slug, "owner": ow.username if ow else "", "temp_password": temp, "emailed": emailed}

@router.post("/api/platform/restaurants", status_code=201, dependencies=[Depends(admin)])
def plat_create(b: AdminCreateIn, db=Depends(get_db)):
    if b.agent_id and not db.exec(select(PlatformAccount).where(PlatformAccount.id == b.agent_id, PlatformAccount.role == "agent")).first(): raise HTTPException(422, "Agente desconocido")
    if not billing.plan_of(db, b.plan) or not (b.trial_days or b.months): raise HTTPException(422, "Plan o duracion no validos")
    r = new_restaurant(db, b.restaurant_name, b.email, "!sin-contrasena", b.tables, b.agent_id, b.contact_name, b.phone, b.city, b.currency, b.timezone, b.language)
    return approve(db, r, b)
@router.post("/api/platform/restaurants/{rid}/approve", dependencies=[Depends(admin)])
def plat_approve(rid: int, b: ApproveIn, db=Depends(get_db)):
    r = get_rest(db, rid)
    if r.status not in billing.LOCKED: raise HTTPException(409, "Ya esta aprobado")
    return approve(db, r, b)
@router.post("/api/platform/restaurants/{rid}/reject", dependencies=[Depends(admin)])
def plat_reject(rid: int, b: ReasonIn, db=Depends(get_db)):
    r = get_rest(db, rid); r.status = "blocked"; db.add(r); db.commit(); billing.log(db, "block", r.id, b.reason); return {"ok": True}

class PlatPatch(BaseModel):
    plan: str | None = Field(None, max_length=20); status: str | None = Field(None, pattern="^(trial|active|suspended|cancelled|blocked)$"); valid_until: str | None = Field(None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    max_tables: int | None = Field(None, ge=0, le=500); max_staff: int | None = Field(None, ge=0, le=200); billing_cycle: str | None = Field(None, pattern="^(month|year)$")
    discount_pct: int | None = Field(None, ge=0, le=100); notes: str | None = Field(None, max_length=500); billing_email: str | None = Field(None, pattern=r"^$|^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=120)
    contact_name: str | None = Field(None, max_length=60); phone: str | None = Field(None, max_length=30); city: str | None = Field(None, max_length=60); agent_id: int | None = None
@router.patch("/api/platform/restaurants/{rid}", dependencies=[Depends(admin)])
def plat_patch(rid: int, b: PlatPatch, db=Depends(get_db)):
    r = get_rest(db, rid); d = b.model_dump(exclude_unset=True)
    if r.status == "pending" and d.get("status") not in (None, "blocked"): raise HTTPException(409, "Usa el boton Aprobar")
    if d.get("plan"):
        p = billing.plan_of(db, d.pop("plan"))
        if not p: raise HTTPException(422, "Plan desconocido")
        billing.apply_plan(r, p)
    if "agent_id" in d:
        aid = d.pop("agent_id")
        if aid and not db.exec(select(PlatformAccount).where(PlatformAccount.id == aid, PlatformAccount.role == "agent")).first(): raise HTTPException(422, "Agente desconocido")
        r.agent_id = aid or None
    for k, v in d.items():
        if v is None: continue
        if k == "valid_until": r.valid_until = datetime.strptime(v, "%Y-%m-%d") + timedelta(hours=23, minutes=59) if v else None
        else: setattr(r, k, v)
    db.add(r); db.commit(); billing.log(db, "update", r.id, json.dumps(b.model_dump(exclude_unset=True))); return {"ok": True}

class PayIn(BaseModel):
    amount_cents: int = Field(ge=0, le=100_000_000); method: str = Field("bank", pattern="^(bank|cash|card|wallet|online|other)$"); months: int = Field(1, ge=0, le=36)
    plan: str | None = Field(None, max_length=20); reference: str = Field("", max_length=100); note: str = Field("", max_length=200)
class ExtendIn(BaseModel): days: int = Field(ge=1, le=365); reason: str = Field("", max_length=200)
def use_plan(db, r, code):
    if code:
        p = billing.plan_of(db, code)
        if not p: raise HTTPException(422, "Plan desconocido")
        billing.apply_plan(r, p)
@router.post("/api/platform/restaurants/{rid}/payments", status_code=201, dependencies=[Depends(admin)])
def plat_payment(rid: int, b: PayIn, db=Depends(get_db)):
    r = get_rest(db, rid); use_plan(db, r, b.plan)
    r.cancel_at_period_end = 0; p = billing.record_payment(db, r, b.amount_cents, b.method, b.months, b.plan or "", b.reference, b.note)
    return {"valid_until": r.valid_until.isoformat() if r.valid_until else None, "payment_id": p.id}
@router.post("/api/platform/restaurants/{rid}/extend", dependencies=[Depends(admin)])
def plat_extend(rid: int, b: ExtendIn, db=Depends(get_db)):
    r = get_rest(db, rid); r.valid_until = max(now(), r.valid_until or now()) + timedelta(days=b.days); db.add(r); db.commit()
    billing.log(db, "extend", r.id, f"+{b.days}d {b.reason}"); return {"valid_until": r.valid_until.isoformat()}
@router.post("/api/platform/restaurants/{rid}/impersonate", dependencies=[Depends(admin)])
def plat_impersonate(rid: int, db=Depends(get_db)):
    r = get_rest(db, rid); u = owner_of(db, rid)
    if not u: raise HTTPException(404)
    if r.status in billing.LOCKED: raise HTTPException(409, "Primero apruebalo")
    billing.log(db, "impersonate", r.id, u.username); t = make_token(r, u); return {"token": t, "url": f"/r/{r.slug}/admin#imp={t}"}
@router.get("/api/platform/restaurants/{rid}/export", dependencies=[Depends(admin)])
def plat_export(rid: int, db=Depends(get_db)):
    r = get_rest(db, rid); billing.log(db, "export", r.id, "")
    return Response(bk.to_gz(bk.export_restaurant(db, r)), media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{r.slug}-export.json.gz"'})

class PwResetIn(BaseModel): password: str = Field(min_length=8, max_length=100)
def sync_owner(db, u):  # el dueno de varias sedes tiene la misma contrasena en todas
    if u.role != "owner": return
    r = db.get(Restaurant, u.restaurant_id)
    if not r or not r.org_id: return
    for o in db.exec(select(User).where(User.role == "owner", User.username == u.username, User.id != u.id)).all():
        r2 = db.get(Restaurant, o.restaurant_id)
        if r2 and r2.org_id == r.org_id: o.password_hash = u.password_hash; o.totp_enabled = u.totp_enabled; o.totp_secret = u.totp_secret; o.recovery_hashes = u.recovery_hashes; db.add(o)
    db.commit()
def set_password(db, u, pw): u.password_hash = hp(pw); u.totp_enabled = 0; u.totp_secret = ""; u.recovery_hashes = ""; db.add(u); db.commit(); sync_owner(db, u)
def setting(db, key, default=""):
    row = db.get(Setting, key)
    return row.value if row else default
def put_setting(db, key, value):
    row = db.get(Setting, key)
    if row: row.value = value; db.add(row)
    else: db.add(Setting(key=key, value=value))
    db.commit()
def billing_currency(db): return setting(db, "billing_currency", os.getenv("BILLING_CURRENCY", "USD"))
def payment_instructions(db): return setting(db, "payment_instructions", os.getenv("PAYMENT_INSTRUCTIONS", ""))
CURRENCIES = "USD EUR GBP PKR INR AED SAR QAR KWD BHD OMR TRY EGP MAD TND DZD NGN GHS KES ZAR TZS UGX ETB BDT LKR NPR IDR MYR SGD THB VND PHP CNY JPY KRW HKD AUD NZD CAD MXN BRL ARS CLP COP PEN CHF SEK NOK DKK PLN CZK HUF RON BGN UAH RUB KZT IQD JOD LBP".split()

@router.post("/api/platform/restaurants/{rid}/reset-owner-password", dependencies=[Depends(admin)])
def plat_reset(rid: int, b: PwResetIn, db=Depends(get_db)):
    u = owner_of(db, rid)
    if not u: raise HTTPException(404)
    if weak_password(b.password, u.username): raise HTTPException(422, "weak_password")
    set_password(db, u, b.password); billing.log(db, "reset_password", rid, u.username); return {"ok": True}
@router.get("/api/platform/users", dependencies=[Depends(admin)])
def plat_users(db=Depends(get_db)):
    rs = {r.id: r for r in db.exec(select(Restaurant)).all()}
    return [user_dict(u, rs.get(u.restaurant_id)) for u in db.exec(select(User).order_by(User.restaurant_id, User.id))]
@router.post("/api/platform/users/{uid}/reset-password", dependencies=[Depends(admin)])
def plat_user_reset(uid: int, db=Depends(get_db)):
    u = db.get(User, uid)
    if not u: raise HTTPException(404)
    pw = temp_password(); set_password(db, u, pw); billing.log(db, "reset_password", u.restaurant_id, u.username); return {"temp_password": pw}
@router.delete("/api/platform/users/{uid}", dependencies=[Depends(admin)])
def plat_user_delete(uid: int, db=Depends(get_db)):
    u = db.get(User, uid)
    if not u: raise HTTPException(404)
    if u.role == "owner" and count(db, User, User.restaurant_id == u.restaurant_id, User.role == "owner") < 2: raise HTTPException(409, "Es el unico propietario: bloquea el restaurante")
    billing.log(db, "delete_user", u.restaurant_id, u.username); db.delete(u); db.commit(); return {"ok": True}
class EmailChange(BaseModel): email: str = Field(pattern=EMAIL, max_length=120)
@router.post("/api/platform/restaurants/{rid}/owner-email", dependencies=[Depends(admin)])
def plat_owner_email(rid: int, b: EmailChange, db=Depends(get_db)):
    r = get_rest(db, rid); u = owner_of(db, rid); email = b.email.lower()
    if not u: raise HTTPException(404)
    if email_taken(db, email): raise HTTPException(409, "Este email ya tiene una cuenta")
    billing.log(db, "owner_email", rid, f"{u.username} -> {email}"); u.username = email; r.billing_email = email; db.add(u); db.add(r); db.commit(); return {"ok": True}

class DeleteIn(BaseModel): confirm: str = Field(max_length=60); password: str = Field(max_length=100); force: bool = False
@router.post("/api/platform/restaurants/{rid}/delete")
def plat_delete(rid: int, b: DeleteIn, request: Request, a=Depends(admin), db=Depends(get_db)):
    r = get_rest(db, rid); check_lock(request, f"pa:{a.id}")
    if not vp(b.password, a.password_hash): failed(request, f"pa:{a.id}"); raise HTTPException(422, "Contrasena incorrecta")
    if b.confirm != r.slug: raise HTTPException(422, "El codigo no coincide")
    keep = count(db, Invoice, Invoice.restaurant_id == rid) or count(db, SubPayment, SubPayment.restaurant_id == rid)
    if keep and not b.force:
        raise HTTPException(409, "Tiene facturas o pagos que normalmente hay que conservar: bloquealo, o borralo de todas formas confirmando que tambien se borran las facturas y pagos")
    if keep: billing.log(db, "force_delete_records", rid, f"invoices+payments of {r.slug}")
    for M in (Invoice, SubPayment):
        for row in db.exec(select(M).where(M.restaurant_id == rid)).all(): db.delete(row)
        db.flush()
    gids = [g.id for g in db.exec(select(OptionGroup).where(OptionGroup.restaurant_id == rid))]; oids = [o.id for o in db.exec(select(Order).where(Order.restaurant_id == rid))]
    batches = [select(Option).where(Option.group_id.in_(gids or [0])), select(OrderLine).where(OrderLine.order_id.in_(oids or [0]))]
    batches += [select(M).where(M.restaurant_id == rid) for M in (WeeklyMenuItem, OptionGroup, TableAlert, Expense, BusinessDay, Order, Item, Category, DiningTable, User, PaymentProof)]
    for q in batches:
        for row in db.exec(q).all(): db.delete(row)
        db.flush()  # respeta el orden de las claves foraneas
    for t in SQLModel.metadata.sorted_tables:   # cualquier otra tabla que apunte al restaurante (resenas, reservas, traducciones...)
        if t.name != "restaurant" and "restaurant_id" in t.c and any(fk.column.table.name == "restaurant" for fk in t.c.restaurant_id.foreign_keys):
            db.exec(t.delete().where(t.c.restaurant_id == rid))
    db.flush()
    slug = r.slug; db.delete(r); db.commit(); storage.delete_uploads(rid); billing.log(db, "delete_restaurant", None, slug); return {"ok": True}

# ---------------------------------------------------------------- admin: panel, pagos, comprobantes
@router.get("/api/platform/dashboard", dependencies=[Depends(admin)])
def plat_dashboard(db=Depends(get_db)):
    rows = [plat_row(db, r) for r in db.exec(select(Restaurant)).all()]; counts = collections.Counter(x["effective"] for x in rows); m0 = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    pays = db.exec(select(SubPayment)).all(); reqs = db.exec(select(PlatformLog).where(PlatformLog.action == "plan_request").order_by(PlatformLog.id.desc()).limit(15)).all()
    names = {x["id"]: x["name"] for x in rows}
    rq = [{"at": q.at.isoformat(), "restaurant_id": q.restaurant_id, "restaurant": names.get(q.restaurant_id, ""), **{k: v for k, v in json.loads(q.detail or "{}").items() if k != "restaurant"}} for q in reqs]
    return {"total": len(rows), "counts": dict(counts), "mrr_cents": sum(x["mrr_cents"] for x in rows), "revenue_month_cents": sum(p.amount_cents for p in pays if p.created_at >= m0), "revenue_total_cents": sum(p.amount_cents for p in pays),
            "users": count(db, User), "agents": count(db, PlatformAccount, PlatformAccount.role == "agent"),
            "pending": [x for x in rows if x["effective"] == "pending"],
            "pending_proofs": [proof_dict(p, names) for p in db.exec(select(PaymentProof).where(PaymentProof.status == "pending").order_by(PaymentProof.id))],
            "commission_due_cents": sum(p.commission_cents for p in pays if not p.commission_paid_at),
            "expiring": [x for x in rows if x["effective"] in ("trial", "active") and x["days_left"] is not None and 0 <= x["days_left"] <= 7], "overdue": [x for x in rows if x["effective"] in ("past_due", "expired")],
            "requests": rq}
def pay_rows(db, month):
    q = select(SubPayment).order_by(SubPayment.id.desc())
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        y, m = int(month[:4]), int(month[5:]); q = q.where(SubPayment.created_at >= datetime(y, m, 1), SubPayment.created_at < datetime(y + (m == 12), m % 12 + 1, 1))
    names = {r.id: r.name for r in db.exec(select(Restaurant)).all()}
    agents = {a.id: a.name for a in db.exec(select(PlatformAccount)).all()}
    proofs = {p.payment_id: p.id for p in db.exec(select(PaymentProof).where(PaymentProof.payment_id != None))}  # noqa: E711
    return [{"id": p.id, "at": p.created_at.isoformat(), "restaurant_id": p.restaurant_id, "restaurant": names.get(p.restaurant_id, "?"), "amount_cents": p.amount_cents, "method": p.method,
             "plan": p.plan_code, "months": p.months, "reference": p.reference, "note": p.note, "proof_id": proofs.get(p.id), "agent": agents.get(p.agent_id, ""),
             "commission_cents": p.commission_cents, "commission_paid": bool(p.commission_paid_at)} for p in db.exec(q).all()]
@router.get("/api/platform/payments", dependencies=[Depends(admin)])
def plat_payments(month: str = "", db=Depends(get_db)): return pay_rows(db, month)
@router.get("/api/platform/payments.csv", dependencies=[Depends(admin)])
def plat_payments_csv(month: str = "", db=Depends(get_db)):
    buf = io.StringIO(); w = csv.writer(buf, delimiter=";"); w.writerow(["Fecha", "Restaurante", "Importe EUR", "Metodo", "Plan", "Meses", "Referencia", "Nota", "Comprobante", "Agente", "Comision EUR"])
    for p in pay_rows(db, month):
        w.writerow([csv_safe(v) for v in [p["at"][:16], p["restaurant"], f"{p['amount_cents'] / 100:.2f}".replace(".", ","), p["method"], p["plan"], p["months"], p["reference"], p["note"],
                    "si" if p["proof_id"] else "no", p["agent"], f"{p['commission_cents'] / 100:.2f}".replace(".", ",")]])
    safe_month = month if re.fullmatch(r"\d{4}-\d{2}", month or "") else "todos"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="pagos-{safe_month}.csv"'})

@router.get("/api/platform/proofs", dependencies=[Depends(admin)])
def plat_proofs(db=Depends(get_db)):
    names = {r.id: r.name for r in db.exec(select(Restaurant)).all()}
    return [proof_dict(p, names) for p in db.exec(select(PaymentProof).order_by(PaymentProof.id.desc()).limit(300))]
@router.post("/api/platform/restaurants/{rid}/proofs", status_code=201)
def plat_proof_add(rid: int, a=Depends(admin), data: bytes = Depends(body_bytes), m: ProofMeta = Depends(), db=Depends(get_db)):
    return proof_dict(add_proof(db, get_rest(db, rid), data, m, a.email, "admin"))
@router.post("/api/platform/payments/{pid}/proof", status_code=201)
def plat_payment_proof(pid: int, a=Depends(admin), data: bytes = Depends(body_bytes), m: ProofMeta = Depends(), db=Depends(get_db)):
    p = db.get(SubPayment, pid)
    if not p: raise HTTPException(404)
    m.amount_cents, m.method, m.months = p.amount_cents, p.method if p.method in ("bank", "cash", "card", "wallet", "online") else "other", p.months
    return proof_dict(add_proof(db, get_rest(db, p.restaurant_id), data, m, a.email, "admin", status="approved", payment_id=p.id, reviewed_at=now()))
def send_proof(p):
    f = storage.folder(p.restaurant_id, "proofs") / p.file
    if not f.is_file(): raise HTTPException(404, "Archivo no encontrado")
    return FileResponse(f, media_type=p.content_type, filename=f"receipt-{p.id}{f.suffix}")  # siempre como descarga
@router.get("/api/platform/proofs/{pid}/file", dependencies=[Depends(admin)])
def plat_proof_file(pid: int, db=Depends(get_db)):
    p = db.get(PaymentProof, pid)
    if not p: raise HTTPException(404)
    return send_proof(p)
class ProofApprove(BaseModel): amount_cents: int = Field(ge=0, le=100_000_000); months: int = Field(ge=0, le=36); plan: str | None = Field(None, max_length=20)
def claim(db, pid, status, note=""):  # una sola vez, aunque se pulse dos veces
    res = db.exec(update(PaymentProof).where(PaymentProof.id == pid, PaymentProof.status == "pending").values(status=status, reviewed_at=now(), review_note=note))
    if res.rowcount != 1: db.rollback(); raise HTTPException(409, "Ya estaba revisado")
    db.commit()
@router.post("/api/platform/proofs/{pid}/approve", dependencies=[Depends(admin)])
def plat_proof_approve(pid: int, b: ProofApprove, db=Depends(get_db)):
    p = db.get(PaymentProof, pid)
    if not p: raise HTTPException(404)
    r = get_rest(db, p.restaurant_id); use_plan(db, r, b.plan); claim(db, pid, "approved")
    r.cancel_at_period_end = 0; pay = billing.record_payment(db, r, b.amount_cents, p.method, b.months, b.plan or "", p.reference, p.note)
    db.refresh(p); p.payment_id = pay.id; db.add(p); db.commit()
    ow = owner_of(db, r.id)
    if ow: mailer.notify(ow.username, f"{r.name}: payment received / pago recibido", f"We received your payment and extended your subscription until {r.valid_until.date() if r.valid_until else '-'}.\nHemos recibido tu pago. Gracias.")
    return {"payment_id": pay.id, "still_pending_approval": r.status in billing.LOCKED}
@router.post("/api/platform/proofs/{pid}/reject", dependencies=[Depends(admin)])
def plat_proof_reject(pid: int, b: ReasonIn, db=Depends(get_db)):
    p = db.get(PaymentProof, pid); claim(db, pid, "rejected", b.reason)
    ow = owner_of(db, p.restaurant_id) if p else None
    if ow: mailer.notify(ow.username, "Payment receipt rejected / comprobante rechazado", f"We could not accept your payment receipt. Reason: {b.reason or '-'}\nPlease send a clearer receipt.")
    return {"ok": True}

# ---------------------------------------------------------------- admin: agentes
class AgentIn(BaseModel): email: str = Field(pattern=EMAIL, max_length=120); name: str = Field(min_length=2, max_length=60); phone: str = Field("", max_length=30); commission_pct: int = Field(10, ge=0, le=100)
class AgentPatch(BaseModel): name: str | None = Field(None, min_length=2, max_length=60); phone: str | None = Field(None, max_length=30); commission_pct: int | None = Field(None, ge=0, le=100); active: bool | None = None
def get_agent(db, aid):
    a = db.get(PlatformAccount, aid)
    if not a or a.role != "agent": raise HTTPException(404)
    return a
def agent_money(db, aid):
    pays = db.exec(select(SubPayment).where(SubPayment.agent_id == aid)).all()
    return {"earned_cents": sum(p.commission_cents for p in pays), "due_cents": sum(p.commission_cents for p in pays if not p.commission_paid_at)}
@router.get("/api/platform/agents", dependencies=[Depends(admin)])
def plat_agents(db=Depends(get_db)):
    return [{"id": a.id, "email": a.email, "name": a.name, "phone": a.phone, "code": a.code, "commission_pct": a.commission_pct, "active": bool(a.active),
             "last_login": a.last_login.isoformat() if a.last_login else "", "restaurants": count(db, Restaurant, Restaurant.agent_id == a.id), **agent_money(db, a.id)}
            for a in db.exec(select(PlatformAccount).where(PlatformAccount.role == "agent").order_by(PlatformAccount.id))]
@router.post("/api/platform/agents", status_code=201, dependencies=[Depends(admin)])
def plat_agent_add(b: AgentIn, db=Depends(get_db)):
    email = b.email.lower()
    if email_taken(db, email): raise HTTPException(409, "Este email ya tiene una cuenta")
    pw = temp_password(); code = "AG-" + secrets.token_hex(3).upper()
    db.add(PlatformAccount(email=email, name=b.name.strip(), phone=b.phone, commission_pct=b.commission_pct, role="agent", code=code, password_hash=hp(pw), must_change_password=1)); db.commit()
    billing.log(db, "agent_add", None, email); return {"temp_password": pw, "code": code}
@router.patch("/api/platform/agents/{aid}", dependencies=[Depends(admin)])
def plat_agent_edit(aid: int, b: AgentPatch, db=Depends(get_db)):
    a = get_agent(db, aid)
    for k, v in b.model_dump(exclude_unset=True).items():
        if v is not None: setattr(a, k, int(v) if k == "active" else v)
    db.add(a); db.commit(); billing.log(db, "agent_edit", None, f"{a.email} {json.dumps(b.model_dump(exclude_unset=True))}"); return {"ok": True}
@router.post("/api/platform/agents/{aid}/reset-password", dependencies=[Depends(admin)])
def plat_agent_reset(aid: int, db=Depends(get_db)):
    a = get_agent(db, aid); pw = temp_password(); set_password(db, a, pw); a.must_change_password = 1; db.add(a); db.commit(); billing.log(db, "agent_reset", None, a.email); return {"temp_password": pw}
@router.post("/api/platform/agents/{aid}/pay-commissions", dependencies=[Depends(admin)])
def plat_agent_pay(aid: int, db=Depends(get_db)):
    a = get_agent(db, aid); pays = db.exec(select(SubPayment).where(SubPayment.agent_id == aid, SubPayment.commission_paid_at == None)).all()  # noqa: E711
    total = sum(p.commission_cents for p in pays)
    for p in pays: p.commission_paid_at = now(); db.add(p)
    db.commit(); billing.log(db, "commission_paid", None, f"{a.email} {total}"); return {"paid_cents": total}

# ---------------------------------------------------------------- agente
def own_restaurant(db, a, rid):
    r = db.get(Restaurant, rid)
    if not r or r.agent_id != a.id: raise HTTPException(404)
    return r
@router.get("/api/agent/overview")
def agent_overview(a=Depends(agent), db=Depends(get_db)):
    rs = db.exec(select(Restaurant).where(Restaurant.agent_id == a.id).order_by(Restaurant.id.desc())).all(); names = {r.id: r.name for r in rs}
    out = []
    for r in rs:
        ow = owner_of(db, r.id)
        out.append({"id": r.id, "name": r.name, "slug": r.slug, "owner": ow.username if ow else "", "contact_name": r.contact_name, "phone": r.phone, "city": r.city,
                    "status": billing.effective_status(r), "valid_until": r.valid_until.date().isoformat() if r.valid_until else ""})
    proofs = db.exec(select(PaymentProof).where(PaymentProof.restaurant_id.in_(list(names) or [0])).order_by(PaymentProof.id.desc())).all()
    pays = db.exec(select(SubPayment).where(SubPayment.agent_id == a.id).order_by(SubPayment.id.desc())).all()
    return {"restaurants": out, "proofs": [proof_dict(p, names) for p in proofs], "commission_pct": a.commission_pct, **agent_money(db, a.id),
            "payments": [{"at": p.created_at.isoformat(), "restaurant": names.get(p.restaurant_id, ""), "amount_cents": p.amount_cents, "commission_cents": p.commission_cents, "paid": bool(p.commission_paid_at)} for p in pays]}
@router.post("/api/agent/restaurants", status_code=201)
def agent_submit(b: CreateIn, request: Request, a=Depends(agent), db=Depends(get_db)):
    limit(request, "agentadd", 30, 3600)
    r = new_restaurant(db, b.restaurant_name, b.email, "!sin-contrasena", b.tables, a.id, b.contact_name, b.phone, b.city, b.currency, b.timezone, b.language)
    mailer.notify(os.getenv("ADMIN_EMAIL", DEFAULT_ADMIN), f"New restaurant from agent {a.name}: {r.name}", f"{r.name} / {b.email}. Approve it in the admin panel.")
    billing.log(db, "agent_submit", r.id, a.email); return {"id": r.id, "status": r.status}
@router.post("/api/agent/restaurants/{rid}/proofs", status_code=201)
def agent_proof(rid: int, request: Request, a=Depends(agent), data: bytes = Depends(body_bytes), m: ProofMeta = Depends(), db=Depends(get_db)):
    limit(request, "proof", 30, 3600)
    return proof_dict(add_proof(db, own_restaurant(db, a, rid), data, m, a.email, "agent"))

# ---------------------------------------------------------------- admin: planes, registro, ajustes
class PlanIn(BaseModel):
    code: str = Field(pattern=r"^[a-z0-9_-]{2,20}$"); name: str = Field(min_length=2, max_length=40); description: str = Field("", max_length=200)
    price_month_cents: int = Field(0, ge=0, le=1_000_000); price_year_cents: int = Field(0, ge=0, le=10_000_000); trial_days: int = Field(0, ge=0, le=365)
    max_tables: int = Field(20, ge=0, le=500); max_staff: int = Field(5, ge=0, le=200); features: dict[str, bool] = Field(default_factory=dict)
    active: bool = True; public: bool = True; sort: int = 0; pay_link_month: str = Field("", pattern=r"^(https://.{3,290})?$"); pay_link_year: str = Field("", pattern=r"^(https://.{3,290})?$")
@router.get("/api/platform/plans", dependencies=[Depends(admin)])
def plat_plans(db=Depends(get_db)):
    used = collections.Counter(r.plan for r in db.exec(select(Restaurant)).all())
    return [{**plan_dict(p, True), "restaurants": used.get(p.code, 0)} for p in db.exec(select(Plan).order_by(Plan.sort, Plan.id)).all()]
@router.post("/api/platform/plans", status_code=201, dependencies=[Depends(admin)])
def plat_plan_add(b: PlanIn, db=Depends(get_db)):
    if billing.plan_of(db, b.code): raise HTTPException(409, "Ya existe ese plan")
    d = b.model_dump(); f = d.pop("features"); d["active"], d["public"] = int(d["active"]), int(d["public"]); db.add(Plan(features_json=json.dumps({k: bool(f.get(k, True)) for k in billing.FEATURES}), **d)); db.commit(); billing.log(db, "plan_add", None, b.code); return {"ok": True}
@router.patch("/api/platform/plans/{code}", dependencies=[Depends(admin)])
def plat_plan_edit(code: str, b: PlanIn, apply: int = 0, db=Depends(get_db)):
    p = billing.plan_of(db, code)
    if not p: raise HTTPException(404)
    d = b.model_dump(); d.pop("code"); f = d.pop("features"); d["active"], d["public"] = int(d["active"]), int(d["public"])
    for k, v in d.items(): setattr(p, k, v)
    p.features_json = json.dumps({k: bool(f.get(k, True)) for k in billing.FEATURES}); db.add(p); db.commit()
    if apply:
        for r in db.exec(select(Restaurant).where(Restaurant.plan == code)).all(): billing.apply_plan(r, p); db.add(r)
        db.commit()
    billing.log(db, "plan_edit", None, f"{code} apply={apply}"); return {"ok": True}
@router.delete("/api/platform/plans/{code}", dependencies=[Depends(admin)])
def plat_plan_del(code: str, db=Depends(get_db)):
    p = billing.plan_of(db, code)
    if not p: raise HTTPException(404)
    if db.exec(select(Restaurant).where(Restaurant.plan == code)).first(): raise HTTPException(409, "Hay restaurantes en este plan: desactivalo en su lugar")
    db.delete(p); db.commit(); billing.log(db, "plan_delete", None, code); return {"ok": True}
@router.get("/api/platform/log", dependencies=[Depends(admin)])
def plat_log(limit_: int = 200, db=Depends(get_db)):
    return [{"at": x.at.isoformat(), "action": x.action, "restaurant_id": x.restaurant_id, "detail": x.detail} for x in db.exec(select(PlatformLog).order_by(PlatformLog.id.desc()).limit(min(max(limit_, 1), 500))).all()]
@router.get("/api/platform/settings", dependencies=[Depends(admin)])
def plat_settings(request: Request, db=Depends(get_db)):
    return {"billing_currency": billing_currency(db), "payment_text": payment_instructions(db), "currencies": CURRENCIES, "your_ip": client_ip(request), "forwarded_for": request.headers.get("x-forwarded-for", ""), "trust_proxy": os.getenv("TRUST_PROXY", ""), "stripe": billing.stripe_on(), "stripe_webhook": bool(os.getenv("STRIPE_WEBHOOK_SECRET")), "smtp": mailer.configured(), "mail_provider": mailer.provider(), "grace_days": billing.GRACE_DAYS,
            "public_url": os.getenv("PUBLIC_URL", ""), "instructions": bool(payment_instructions(db)), "reminders": os.getenv("BILLING_AUTO", "1") == "1",
            "production": os.getenv("ENV") == "production", "secret_key": bool(os.getenv("SECRET_KEY"))}
class SettingsPut(BaseModel):
    billing_currency: str = Field(pattern="^[A-Z]{3}$"); payment_instructions: str = Field("", max_length=1500)
@router.put("/api/platform/settings", dependencies=[Depends(admin)])
def plat_settings_put(b: SettingsPut, db=Depends(get_db)):
    if b.billing_currency not in CURRENCIES: raise HTTPException(422, "Moneda no valida")
    put_setting(db, "billing_currency", b.billing_currency); put_setting(db, "payment_instructions", b.payment_instructions.strip())
    billing.log(db, "settings", None, f"currency={b.billing_currency}"); return {"ok": True}
class MailTest(BaseModel): to: str = Field(pattern=EMAIL, max_length=120)
@router.post("/api/platform/mail/test")
def plat_mail_test(b: MailTest, request: Request, a=Depends(admin)):
    limit(request, "mailtest", 10, 3600)
    if not mailer.configured(): raise HTTPException(503, "Correo no configurado: define BREVO_API_KEY (o RESEND_API_KEY, o SMTP_HOST) y MAIL_FROM")
    try: mailer.send(b.to, "StarOps: test email", "If you can read this, email works.")
    except Exception as e: raise HTTPException(502, "El proveedor rechazo el envio: " + str(e)[:80])
    return {"ok": True}
@router.post("/api/platform/reminders/run", dependencies=[Depends(admin)])
def plat_reminders(db=Depends(get_db)): return {"sent": billing.run_reminders(db, send_mail), "smtp": mailer.configured()}

# ---------------------------------------------------------------- admin: base de datos, archivos y copias
@router.get("/api/platform/system", dependencies=[Depends(admin)])
def plat_system(db=Depends(get_db)):
    kind = engine.url.get_backend_name()
    if kind == "sqlite":
        f = Path(engine.url.database); location = str(f.resolve()); size = f.stat().st_size if f.exists() else 0
    else:
        location = engine.url.render_as_string(hide_password=True); size = db.exec(text("select pg_database_size(current_database())")).one()[0]
    tables = {M.__tablename__: count(db, M) for M in (Restaurant, User, Item, Order, Invoice, SubPayment, PaymentProof, PlatformAccount)}
    files = sorted((f for f in bk.bdir().iterdir() if f.is_file() and f.name.startswith("db-")), key=lambda x: x.name, reverse=True)
    disk = shutil.disk_usage(storage.data_dir())
    return {"database": kind, "location": location, "size_bytes": size, "rows": tables, "uploads_dir": str(storage.uploads_dir().resolve()), "uploads_bytes": storage.dir_size(storage.uploads_dir()),
            "backup_dir": str(bk.bdir().resolve()), "backups": [{"name": f.name, "size": f.stat().st_size} for f in files[:14]],
            "last_backup": datetime.utcfromtimestamp(files[0].stat().st_mtime).isoformat() if files else "", "disk_free_bytes": disk.free, "disk_total_bytes": disk.total}
@router.post("/api/platform/system/backup", status_code=201)
def plat_backup(request: Request, a=Depends(admin), db=Depends(get_db)):
    limit(request, "fullbackup", 6, 3600)
    try: files = bk.run_backup()
    except Exception: raise HTTPException(500, "La copia ha fallado: revisa el registro del servidor")
    billing.log(db, "backup", None, a.email); return {"restaurants": len(files)}
class PwConfirm(BaseModel): password: str = Field(max_length=100)
@router.post("/api/platform/system/backup/download")
def plat_backup_download(b: PwConfirm, request: Request, a=Depends(admin), db=Depends(get_db)):
    """Toda la base de datos y los archivos: pide la contrasena otra vez."""
    check_lock(request, f"pa:{a.id}"); limit(request, "fullbackup", 6, 3600)
    if not vp(b.password, a.password_hash): failed(request, f"pa:{a.id}"); raise HTTPException(422, "Contrasena incorrecta")
    try: bk.run_backup()
    except Exception: raise HTTPException(500, "La copia ha fallado")
    dumps = sorted(bk.bdir().glob("db-*"), key=lambda x: x.stat().st_mtime)
    if not dumps: raise HTTPException(503, "No se pudo copiar la base de datos (falta pg_dump)")
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False); tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(dumps[-1], dumps[-1].name)
        for f in storage.uploads_dir().rglob("*"):
            if f.is_file(): z.write(f, Path("uploads") / f.relative_to(storage.uploads_dir()))
    billing.log(db, "backup_download", None, f"{a.email} ip={client_ip(request)}")
    return FileResponse(tmp.name, media_type="application/zip", filename=f"starops-full-{now():%Y%m%d-%H%M}.zip", background=BackgroundTask(os.unlink, tmp.name))
