"""Correo saliente. Prioridad: Brevo (API HTTPS) > Resend (API HTTPS) > SMTP.
Render y otros hostings gratuitos bloquean los puertos SMTP, por eso hay opciones por HTTPS."""
import base64, os, smtplib, threading
from email.message import EmailMessage
import httpx

def provider():
    if os.getenv("BREVO_API_KEY"): return "brevo"
    if os.getenv("RESEND_API_KEY"): return "resend"
    if os.getenv("SMTP_HOST"): return "smtp"
    return ""
def configured(): return bool(provider() and sender())
def sender(): return os.getenv("MAIL_FROM") or os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or ""
def _name(): return os.getenv("MAIL_FROM_NAME", "StarOps")

def send(to, subject, body, data=None, fname="", subtype="pdf"):
    """Envia un correo o lanza RuntimeError. `data` = bytes adjuntos (opcional)."""
    p = provider(); frm = sender()
    if not p or not frm: raise RuntimeError("mail_not_configured")
    if p == "brevo":
        j = {"sender": {"name": _name(), "email": frm}, "to": [{"email": to}], "subject": subject, "textContent": body}
        if data is not None: j["attachment"] = [{"name": fname or "file", "content": base64.b64encode(data).decode()}]
        r = httpx.post("https://api.brevo.com/v3/smtp/email", json=j, headers={"api-key": os.environ["BREVO_API_KEY"]}, timeout=20)
    elif p == "resend":
        j = {"from": f"{_name()} <{frm}>", "to": [to], "subject": subject, "text": body}
        if data is not None: j["attachments"] = [{"filename": fname or "file", "content": base64.b64encode(data).decode()}]
        r = httpx.post("https://api.resend.com/emails", json=j, headers={"Authorization": "Bearer " + os.environ["RESEND_API_KEY"]}, timeout=20)
    else:
        msg = EmailMessage(); msg["From"] = frm; msg["To"] = to; msg["Subject"] = subject; msg.set_content(body)
        if data is not None: msg.add_attachment(data, maintype="application", subtype=subtype, filename=fname or "file")
        with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
            s.starttls()
            if os.getenv("SMTP_USER"): s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
            s.send_message(msg)
        return
    if r.status_code >= 300: raise RuntimeError(f"mail_error_{r.status_code}")

def notify(to, subject, body):
    """Aviso sin esperar y sin romper nada si falla (hilo aparte)."""
    if not to or "@" not in to or not configured(): return False
    def run():
        try: send(to, subject, body)
        except Exception as e: print("AVISO: no se pudo enviar el correo:", type(e).__name__, flush=True)
    threading.Thread(target=run, daemon=True).start(); return True
