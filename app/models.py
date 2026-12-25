from datetime import datetime, timezone
from typing import Optional
from pydantic import NaiveDatetime
from sqlalchemy import UniqueConstraint
from sqlmodel import SQLModel, Field
def now(): return datetime.now(timezone.utc).replace(tzinfo=None)
class Restaurant(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    slug: str = Field(index=True, unique=True); name: str; currency: str = "EUR"
    max_tables: int = Field(default=50, sa_column_kwargs={"server_default": "50"})  # limite del plan
    extra_item_pct: int = Field(default=30, sa_column_kwargs={"server_default": "30"})  # pct extra por los demas platos
    legal_name: str = Field(default="", sa_column_kwargs={"server_default": ""}); nif: str = Field(default="", sa_column_kwargs={"server_default": ""}); address: str = Field(default="", sa_column_kwargs={"server_default": ""}); backup_email: str = Field(default="", sa_column_kwargs={"server_default": ""})
    vat_pct: int = Field(default=10, sa_column_kwargs={"server_default": "10"})
    plan: str = Field(default="basic", sa_column_kwargs={"server_default": "basic"}); status: str = Field(default="active", sa_column_kwargs={"server_default": "active"}); valid_until: Optional[NaiveDatetime] = None
    max_staff: int = Field(default=10, sa_column_kwargs={"server_default": "10"})
    weekly_menu: int = Field(default=0, sa_column_kwargs={"server_default": "0"})  # menu semanal opcional
    billing_cycle: str = Field(default="month", sa_column_kwargs={"server_default": "month"}); cancel_at_period_end: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    stripe_customer_id: str = Field(default="", sa_column_kwargs={"server_default": ""}); stripe_subscription_id: str = Field(default="", sa_column_kwargs={"server_default": ""}); billing_email: str = Field(default="", sa_column_kwargs={"server_default": ""})
    notes: str = Field(default="", sa_column_kwargs={"server_default": ""}); discount_pct: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); reminder_key: str = Field(default="", sa_column_kwargs={"server_default": ""}); created_at: Optional[NaiveDatetime] = None
    contact_name: str = Field(default="", sa_column_kwargs={"server_default": ""}); phone: str = Field(default="", sa_column_kwargs={"server_default": ""}); city: str = Field(default="", sa_column_kwargs={"server_default": ""})
    agent_id: Optional[int] = None; approved_at: Optional[NaiveDatetime] = None
    timezone: str = Field(default="UTC", sa_column_kwargs={"server_default": "UTC"}); language: str = Field(default="en", sa_column_kwargs={"server_default": "en"}); logo: str = Field(default="", sa_column_kwargs={"server_default": ""})
    org_id: Optional[int] = Field(default=None, index=True); branch_of: Optional[int] = None  # branch_of = id de la sede principal
    delivery_on: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); delivery_fee_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); delivery_min_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    reservations_on: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); paper_mm: int = Field(default=80, sa_column_kwargs={"server_default": "80"})
    wifi_on: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); wifi_ssid: str = Field(default="", sa_column_kwargs={"server_default": ""}); wifi_pass: str = Field(default="", sa_column_kwargs={"server_default": ""})
    wifi_sec: str = Field(default="WPA", sa_column_kwargs={"server_default": "WPA"}); wifi_hidden: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    stripe_on: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); stripe_key: str = Field(default="", sa_column_kwargs={"server_default": ""})  # clave secreta de Stripe, cifrada
    rest_lat: Optional[float] = None; rest_lng: Optional[float] = None  # ubicacion del local (mapa de reparto)
class Org(SQLModel, table=True):  # un dueno con varias sedes
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = ""; owner_email: str = Field(default="", index=True); created_at: Optional[NaiveDatetime] = Field(default_factory=now)
class Setting(SQLModel, table=True):  # ajustes del admin del software editables desde el panel
    key: str = Field(primary_key=True); value: str = ""
class Review(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("order_id", "item_id"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True); order_id: int = Field(foreign_key="order.id"); item_id: int = Field(index=True)
    rating: int; comment: str = ""; customer_name: str = ""; created_at: NaiveDatetime = Field(default_factory=now)
class Reservation(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True); code: str = Field(index=True, unique=True)
    name: str; phone: str = ""; email: str = ""; guests: int = 2; at: NaiveDatetime  # hora local del restaurante
    note: str = ""; status: str = "pending"; table_no: str = ""; created_at: NaiveDatetime = Field(default_factory=now)
class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    username: str; password_hash: str; role: str  # owner | cashier | waiter | kitchen
    totp_secret: str = Field(default="", sa_column_kwargs={"server_default": ""}); totp_enabled: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); totp_last_step: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); recovery_hashes: str = Field(default="", sa_column_kwargs={"server_default": ""})
    last_login: Optional[NaiveDatetime] = None
class Category(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    name: str; name_en: Optional[str] = None; sort: int = 0
class Item(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    category_id: int = Field(foreign_key="category.id")
    name: str; name_en: Optional[str] = None; description: str = ""; description_en: Optional[str] = None; price_cents: int; available: bool = True
    prep_minutes: int = Field(default=8, sa_column_kwargs={"server_default": "8"})
    model: Optional[str] = None; size_cm: Optional[int] = None; allergens: str = ""
    image: str = Field(default="", sa_column_kwargs={"server_default": ""})
class Order(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("restaurant_id", "day", "number"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    day: str = ""; number: int; track_code: str = Field(index=True, unique=True)
    channel: str; table_no: str = ""; customer_name: str = ""; note: str = ""
    status: str = "new"; payment_method: str = "cash"; paid: bool = False
    tip_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    eta_minutes: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    started_at: Optional[NaiveDatetime] = None; paid_at: Optional[NaiveDatetime] = None
    revision: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); modified_at: Optional[NaiveDatetime] = None
    total_cents: int = 0; created_at: NaiveDatetime = Field(default_factory=now)
    phone: str = Field(default="", sa_column_kwargs={"server_default": ""}); address: str = Field(default="", sa_column_kwargs={"server_default": ""})
    delivery_fee_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); request_id: Optional[str] = Field(default=None, index=True)
    cust_lat: Optional[float] = None; cust_lng: Optional[float] = None  # pin GPS que compartio el cliente
    rider_id: Optional[int] = Field(default=None, index=True); rider_name: str = Field(default="", sa_column_kwargs={"server_default": ""})
    dstatus: str = Field(default="", sa_column_kwargs={"server_default": ""})  # "" | assigned | picked | delivered
    rider_eta_min: int = Field(default=0, sa_column_kwargs={"server_default": "0"})  # minutos de viaje que da el repartidor
    eta_set_at: Optional[NaiveDatetime] = None; assigned_at: Optional[NaiveDatetime] = None; picked_at: Optional[NaiveDatetime] = None; delivered_at: Optional[NaiveDatetime] = None
    cust_ok: int = Field(default=0, sa_column_kwargs={"server_default": "0"})  # 1 = el cliente confirmo que lo recibio, 2 = dijo que hay un problema
    stripe_session: str = Field(default="", sa_column_kwargs={"server_default": ""})
class RiderPos(SQLModel, table=True):
    user_id: int = Field(primary_key=True); restaurant_id: int = Field(index=True)
    lat: float; lng: float; acc: int = 0; updated_at: NaiveDatetime = Field(default_factory=now)
class OrderLine(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="order.id", index=True)
    item_id: int; name: str; name_en: Optional[str] = None; qty: int; price_cents: int; options: str = "[]"  # JSON: [{name, price_cents}]
class OptionGroup(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    item_id: int = Field(foreign_key="item.id", index=True)
    name: str; name_en: Optional[str] = None; required: bool = False; multi: bool = False; sort: int = 0
class Option(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    group_id: int = Field(foreign_key="optiongroup.id", index=True)
    name: str; name_en: Optional[str] = None; price_cents: int = 0
class DiningTable(SQLModel, table=True):
    __tablename__ = "dining_table"
    __table_args__ = (UniqueConstraint("restaurant_id", "number"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    number: int
class BusinessDay(SQLModel, table=True):
    __tablename__ = "business_day"
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    opened_at: NaiveDatetime = Field(default_factory=now); closed_at: Optional[NaiveDatetime] = None
    opening_cash_cents: int = 0; counted_cash_cents: Optional[int] = None; notes: str = ""
    share_code: str = Field(default="", index=True); report_json: str = ""
class Expense(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    created_at: NaiveDatetime = Field(default_factory=now); description: str; amount_cents: int; method: str = "cash"
class TableAlert(SQLModel, table=True):
    __tablename__ = "table_alert"
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    table_no: str; reason: str = "help"; created_at: NaiveDatetime = Field(default_factory=now); resolved_at: Optional[NaiveDatetime] = None
class Invoice(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("restaurant_id", "series", "number"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    order_id: Optional[int] = Field(default=None, index=True)
    series: str; number: int; full_number: str
    kind: str = "F2"  # F2 factura simplificada | R5 rectificativa de simplificada
    issued_at: NaiveDatetime = Field(default_factory=now); fecha_exp: str = ""; gen_at: str = ""
    total_cents: int; base_cents: int; vat_cents: int; vat_pct: int; tip_cents: int = 0
    payment_method: str = "cash"; customer_name: str = ""
    issuer_nif: str; issuer_name: str; issuer_address: str
    rectifies_id: Optional[int] = None; reason: str = ""
    lines_json: str = "[]"; prev_hash: str = ""; hash: str = Field(default="", index=True)
class Plan(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    code: str = Field(index=True, unique=True); name: str; description: str = ""
    price_month_cents: int = 0; price_year_cents: int = 0; trial_days: int = 0
    max_tables: int = 20; max_staff: int = 5; features_json: str = "{}"; active: int = 1; public: int = 1; sort: int = 0
    pay_link_month: str = ""; pay_link_year: str = ""
class SubPayment(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    amount_cents: int = 0; currency: str = "EUR"; method: str = "bank"; plan_code: str = ""; months: int = 0
    reference: str = Field(default="", index=True); note: str = ""; created_at: NaiveDatetime = Field(default_factory=now); period_end: Optional[NaiveDatetime] = None
    agent_id: Optional[int] = None; commission_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"}); commission_paid_at: Optional[NaiveDatetime] = None
class PlatformAccount(SQLModel, table=True):  # dueno del software (admin) y agentes comerciales
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True); name: str = ""; phone: str = ""; password_hash: str = ""; role: str = "agent"
    active: int = 1; commission_pct: int = 0; code: str = ""; must_change_password: int = 0
    totp_secret: str = ""; totp_enabled: int = 0; totp_last_step: int = 0; recovery_hashes: str = ""
    created_at: Optional[NaiveDatetime] = Field(default_factory=now); last_login: Optional[NaiveDatetime] = None
class PaymentProof(SQLModel, table=True):  # comprobante de un pago fuera de linea
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    uploaded_by: str = ""; uploader_role: str = ""; amount_cents: int = 0; method: str = "bank"; months: int = 1; reference: str = ""; note: str = ""
    file: str = ""; file_name: str = ""; content_type: str = ""; size: int = 0; status: str = "pending"
    created_at: Optional[NaiveDatetime] = Field(default_factory=now); reviewed_at: Optional[NaiveDatetime] = None; review_note: str = ""; payment_id: Optional[int] = None
class PlatformLog(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    at: NaiveDatetime = Field(default_factory=now); action: str = Field(index=True); restaurant_id: Optional[int] = None; detail: str = ""
class WeeklyMenuItem(SQLModel, table=True):
    __tablename__ = "weeklymenuitem"
    __table_args__ = (UniqueConstraint("restaurant_id", "weekday", "item_id"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    weekday: int  # 0 = lunes ... 6 = domingo
    item_id: int = Field(foreign_key="item.id"); sort: int = 0

class Translation(SQLModel, table=True):  # texto de la carta traducido automaticamente (el original sigue en item/category/...)
    __table_args__ = (UniqueConstraint("restaurant_id", "kind", "ref_id", "field", "lang"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(index=True); kind: str; ref_id: int; field: str; lang: str; text: str = ""
class UiText(SQLModel, table=True):  # idioma de la interfaz generado por el admin: lang -> JSON {"I18N":{..},"TX":{..},"H":{..}}
    lang: str = Field(primary_key=True); data: str = "{}"; created_at: NaiveDatetime = Field(default_factory=now)
class AiKey(SQLModel, table=True):  # claves de Gemini (varias, con limites propios); las pone el admin, el dueno no hace nada
    id: Optional[int] = Field(default=None, primary_key=True)
    label: str = ""; secret: str = ""; enabled: int = 1; daily_limit: int = 0   # 0 = sin limite propio
    day: str = ""; used_today: int = 0; total_used: int = 0; errors: int = 0
    cooldown_until: NaiveDatetime = Field(default_factory=now); last_error: str = ""; last_used: Optional[NaiveDatetime] = None
    created_at: NaiveDatetime = Field(default_factory=now)
