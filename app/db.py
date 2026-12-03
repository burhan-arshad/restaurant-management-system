import os
from sqlmodel import create_engine
DB = os.getenv("DATABASE_URL", "sqlite:///./data.db")
for a in ("postgres://", "postgresql://"):
    if DB.startswith(a): DB = DB.replace(a, "postgresql+psycopg://", 1)
engine = create_engine(DB, connect_args={"check_same_thread": False} if DB.startswith("sqlite") else {}, pool_pre_ping=True)
