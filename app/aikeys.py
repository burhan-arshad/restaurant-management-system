"""Reserva de claves Gemini: varias claves, limite diario propio, pausa automatica con 429, cambio de modelo. Todo lo maneja el admin de la plataforma."""
import base64, hashlib, os, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from cryptography.fernet import Fernet, InvalidToken
from sqlmodel import Session, select
from .db import engine
from .models import AiKey, Setting, now
from .security import SECRET

PRESETS = ["gemini-flash-lite-latest", "gemini-flash-latest", "gemini-2.5-flash-lite", "gemini-2.5-flash"]
DEFAULT_MODEL = "gemini-flash-lite-latest"
_F = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"aikeys|" + (SECRET if isinstance(SECRET, bytes) else str(SECRET).encode())).digest()))
def seal(k): return _F.encrypt(k.encode()).decode()
def unseal(s):
    try: return _F.decrypt(s.encode()).decode()
    except (InvalidToken, ValueError): return ""
def mask(k): return (k[:4] + "…" + k[-4:]) if len(k) > 10 else "…"
def pacific_day(): return datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")  # la cuota diaria de Google se renueva a medianoche de California
def until_midnight():
    n = datetime.now(ZoneInfo("America/Los_Angeles")); m = (n + timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return (m.astimezone(ZoneInfo("UTC")).replace(tzinfo=None))

def _get(db, key, default=""):
    row = db.get(Setting, key); return row.value if row else default
def models():
    with Session(engine) as db: return _get(db, "ai_model", os.getenv("GEMINI_MODEL", DEFAULT_MODEL)), _get(db, "ai_model_fallback", "")

_C = {"t": 0, "v": False}
def bust(): _C["t"] = 0
def available():
    """True si hay alguna clave Gemini utilizable (guardada o en el entorno). Cache corta: se pregunta en cada carta."""
    if time.time() - _C["t"] > 10:
        try:
            with Session(engine) as db: _C["v"] = bool(db.exec(select(AiKey.id).where(AiKey.enabled == 1)).first())
        except Exception: _C["v"] = False
        _C["t"] = time.time()
    return _C["v"] or bool(os.getenv("GEMINI_API_KEY"))

def candidates():
    """[(key_id|None, secret)] ordenadas: sin pausa, bajo su limite diario, la menos usada hoy primero."""
    out = []; day = pacific_day(); t = now()
    with Session(engine) as db:
        for k in db.exec(select(AiKey).where(AiKey.enabled == 1)).all():
            used = k.used_today if k.day == day else 0
            if k.cooldown_until > t or (k.daily_limit and used >= k.daily_limit): continue
            s = unseal(k.secret)
            if s: out.append((used, k.id, s))
    out.sort(key=lambda x: x[0]); res = [(i, s) for _, i, s in out]
    if os.getenv("GEMINI_API_KEY"): res.append((None, os.environ["GEMINI_API_KEY"]))
    return res

def record(kid, status=200, err=""):
    """Anota el uso. 429 por minuto -> pausa 70 s; 429 diario -> hasta la medianoche de Google; 400/401/403 -> clave mala, pausa 6 h."""
    if kid is None: return
    with Session(engine) as db:
        k = db.get(AiKey, kid)
        if not k: return
        day = pacific_day()
        if k.day != day: k.day = day; k.used_today = 0
        k.used_today += 1; k.total_used += 1; k.last_used = now()
        if status >= 400:
            k.errors += 1; k.last_error = f"{status}: {err}"[:200]
            low = err.lower()
            if status == 429: k.cooldown_until = until_midnight() if ("perday" in low.replace(" ", "").replace("_", "") or "per day" in low) else now() + timedelta(seconds=70)
            elif status in (400, 401, 403): k.cooldown_until = now() + timedelta(hours=6)
            else: k.cooldown_until = now() + timedelta(seconds=30)
        else: k.last_error = ""
        db.add(k); db.commit()
