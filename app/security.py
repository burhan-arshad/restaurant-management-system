"""Contrasenas, tokens, limites de intentos y cabeceras de seguridad."""
import collections, hashlib, hmac, os, re, secrets, time
from datetime import datetime, timedelta
import jwt
from fastapi import HTTPException, Request
from . import storage

def hp(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()}"
def vp(pw, stored): return hmac.compare_digest(hp(pw, stored.split("$")[0]), stored)
def pw_mark(u): return hashlib.sha256(u.password_hash.encode()).hexdigest()[:16]  # cambia al cambiar la contrasena
def temp_password(): return "-".join(secrets.token_urlsafe(4) for _ in range(3))

def load_secret():
    s = os.getenv("SECRET_KEY", "")
    if os.getenv("ENV") == "production":
        if len(s) < 32: raise RuntimeError("Define SECRET_KEY (32 caracteres o mas) en produccion")
        return s
    if s: return s
    f = storage.data_dir() / "secret.key"  # nunca una clave fija conocida: se genera una por instalacion
    if not f.exists(): f.write_text(secrets.token_urlsafe(48))
    return f.read_text().strip()

SECRET = load_secret()
def make_token(r, u): return jwt.encode({"rid": r.id, "role": u.role, "uid": u.id, "pv": pw_mark(u), "exp": datetime.utcnow() + timedelta(hours=12)}, SECRET, algorithm="HS256")

HITS = collections.defaultdict(list)  # en memoria: la aplicacion corre en UN solo proceso
def client_ip(req):
    if os.getenv("TRUST_PROXY"):  # TRUST_PROXY=N: numero de proxies propios delante; solo las N ultimas direcciones las ponen ellos
        n = max(1, int(os.getenv("TRUST_PROXY") or 1)) if os.getenv("TRUST_PROXY", "").isdigit() else 1
        h = [x.strip() for x in req.headers.get("x-forwarded-for", "").split(",") if x.strip()]
        if h: return h[-n] if len(h) >= n else h[0]
    return req.client.host if req.client else "?"
def _recent(k, per):
    t = time.time(); HITS[k] = [x for x in HITS[k] if t - x < per]; return HITS[k]
def limit(req: Request, key, n=10, per=60):
    if len(HITS) > 20000: HITS.clear()
    h = _recent((key, client_ip(req)), per)
    if len(h) >= n: raise HTTPException(429, "Demasiadas peticiones")
    h.append(time.time())
FAIL_WINDOW = 900
def check_lock(req, account):  # 8 fallos desde una IP, o 50 en total, bloquean la cuenta 15 minutos
    if len(_recent(("fail", account, client_ip(req)), FAIL_WINDOW)) >= 8 or len(_recent(("fail", account), FAIL_WINDOW)) >= 50:
        raise HTTPException(429, "Demasiados intentos fallidos. Espera 15 minutos")
def failed(req, account):
    t = time.time(); HITS[("fail", account, client_ip(req))].append(t); HITS[("fail", account)].append(t)

def csv_safe(v):  # evita formulas en Excel (=, +, -, @) con datos escritos por clientes
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' blob: https://www.gstatic.com; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' data: blob: https://www.gstatic.com; "
       "worker-src 'self' blob:; frame-ancestors 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")
UPLOAD = re.compile(r"^/api/.*/(proofs|proof|model|image|logo)$")

class Guard:
    """Middleware ASGI: limita el tamano de las peticiones y anade las cabeceras de seguridad."""
    def __init__(self, app): self.app = app
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http": return await self.app(scope, receive, send)
        path = scope["path"]
        cap = storage.MAX_MODEL + 1024 if UPLOAD.match(path) else 256 * 1024
        headers = dict(scope["headers"]); size = [0]
        extra = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"SAMEORIGIN"), (b"referrer-policy", b"same-origin"), (b"content-security-policy", CSP.encode())]
        if os.getenv("ENV") == "production": extra.append((b"strict-transport-security", b"max-age=31536000"))
        if path.startswith("/api/"): extra.append((b"cache-control", b"no-store"))
        async def out(m):
            if m["type"] == "http.response.start": m["headers"] = list(m.get("headers", [])) + extra
            await send(m)
        async def too_big():
            await out({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail":"Peticion demasiado grande"}'})
        try: declared = int(headers.get(b"content-length", b"0"))
        except ValueError: declared = cap + 1
        if declared > cap: return await too_big()
        async def inp():
            m = await receive()
            if m["type"] == "http.request":
                size[0] += len(m.get("body", b""))
                if size[0] > cap: raise HTTPException(413, "Peticion demasiado grande")
            return m
        await self.app(scope, inp, out)
