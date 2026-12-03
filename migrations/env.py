from alembic import context
from sqlmodel import SQLModel
from app.db import engine
import app.models  # noqa: registra las tablas
def run():
    with engine.connect() as c:
        context.configure(connection=c, target_metadata=SQLModel.metadata, render_as_batch=True)
        with context.begin_transaction(): context.run_migrations()
run()
