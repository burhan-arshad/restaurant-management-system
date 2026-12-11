import os
from sqlalchemy import event
from sqlmodel import Session, create_engine
DB = os.getenv("DATABASE_URL", "sqlite:///./data.db")
for a in ("postgres://", "postgresql://"):
    if DB.startswith(a): DB = DB.replace(a, "postgresql+psycopg://", 1)
if DB.startswith("sqlite"):
    engine = create_engine(DB, connect_args={"check_same_thread": False, "timeout": 30}, pool_pre_ping=True, pool_size=20, max_overflow=30)
    @event.listens_for(engine, "connect")
    def _pragmas(conn, _):  # WAL: se puede leer mientras otro escribe
        c = conn.cursor(); c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA busy_timeout=30000"); c.close()
else:
    engine = create_engine(DB, pool_pre_ping=True, pool_size=int(os.getenv("DB_POOL", "20")), max_overflow=30, pool_recycle=1800)
def get_db():
    with Session(engine) as s: yield s
