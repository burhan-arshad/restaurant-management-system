"""Restaurar un backup JSON como restaurante nuevo:  python -m app.restore backups/mi-restaurante-20261204-0300.json.gz [--slug nuevo-slug]"""
import gzip, json, sys
from sqlmodel import Session, SQLModel
from .db import engine
from .backup import import_restaurant
if __name__ == "__main__":
    path = sys.argv[1]; slug = sys.argv[sys.argv.index("--slug") + 1] if "--slug" in sys.argv else None
    SQLModel.metadata.create_all(engine)  # en una base vacia crea las tablas; si ya existen no toca nada
    with Session(engine) as db: print("Restaurado como:", import_restaurant(db, json.loads(gzip.open(path, "rt", encoding="utf-8").read()), slug).slug)
