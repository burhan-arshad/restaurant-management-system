"""Recuperar el acceso del admin del software (en el servidor):  python -m app.admin_reset [email]"""
import sys
from sqlmodel import Session, select
from .db import engine
from .models import PlatformAccount
from .security import hp, temp_password
if __name__ == "__main__":
    with Session(engine) as db:
        q = select(PlatformAccount).where(PlatformAccount.role == "admin")
        if len(sys.argv) > 1: q = q.where(PlatformAccount.email == sys.argv[1].lower())
        a = db.exec(q).first()
        if not a: sys.exit("No hay ninguna cuenta de admin con ese email")
        pw = temp_password(); a.password_hash = hp(pw); a.must_change_password = 1; a.active = 1; a.totp_enabled = 0; a.totp_secret = ""; a.recovery_hashes = ""
        db.add(a); db.commit(); print(f"Email: {a.email}\nContrasena temporal: {pw}")
