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
class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    username: str; password_hash: str; role: str  # owner | kitchen
class Category(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    name: str; name_en: Optional[str] = None; sort: int = 0
class Item(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    category_id: int = Field(foreign_key="category.id")
    name: str; name_en: Optional[str] = None; description: str = ""; description_en: Optional[str] = None; price_cents: int; available: bool = True
    model: Optional[str] = None; size_cm: Optional[int] = None; allergens: str = ""
class Order(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("restaurant_id", "day", "number"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    restaurant_id: int = Field(foreign_key="restaurant.id", index=True)
    day: str = ""; number: int; track_code: str = Field(index=True, unique=True)
    channel: str; table_no: str = ""; customer_name: str = ""; note: str = ""
    status: str = "new"; payment_method: str = "cash"; paid: bool = False
    tip_cents: int = Field(default=0, sa_column_kwargs={"server_default": "0"})
    total_cents: int = 0; created_at: NaiveDatetime = Field(default_factory=now)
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
