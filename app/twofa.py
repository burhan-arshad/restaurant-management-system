import base64, hashlib, hmac, secrets, struct, time
from urllib.parse import quote
def new_secret(): return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
def totp_at(secret, step):
    h = hmac.new(base64.b32decode(secret + "=" * (-len(secret) % 8)), struct.pack(">Q", step), "sha1").digest(); o = h[-1] & 15
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7fffffff) % 1000000:06d}"
def totp_ok(user, code):  # +-30 s, y un codigo no se puede reutilizar
    code = (code or "").strip().replace(" ", ""); step = int(time.time() // 30)
    for s in (step - 1, step, step + 1):
        if s > user.totp_last_step and hmac.compare_digest(totp_at(user.totp_secret, s), code): user.totp_last_step = s; return True
    return False
def uri(secret, name, issuer="StarOps"): return f"otpauth://totp/{quote(issuer)}:{quote(name)}?secret={secret}&issuer={quote(issuer)}&digits=6&period=30"
def hash_code(c): return hashlib.sha256(c.strip().lower().encode()).hexdigest()
def new_recovery(n=8): return [secrets.token_hex(5) for _ in range(n)]
