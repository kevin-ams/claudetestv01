"""Envío de los reportes por correo con la API de Resend (sin depender de conectores).

La clave se toma de RESEND_API_KEY. Si no existe, se envía un valor de relleno y el proxy
del entorno inyecta la credencial guardada para api.resend.com.
"""
import base64, json, os, urllib.error, urllib.request

FROM = "Kevin Marroquín <kevin@amscreativeint.com>"
TO = ["kamsmarro@gmail.com", "kevin.marroquinsandoval@galileo.edu"]


def send(subject, html, text, attachments=(), idempotency_key=None):
    payload = {"from": FROM, "to": TO, "subject": subject, "html": html, "text": text}
    if attachments:
        payload["attachments"] = [{"filename": os.path.basename(p), "content": base64.b64encode(open(p, "rb").read()).decode()} for p in attachments]
    headers = {"Authorization": "Bearer " + os.environ.get("RESEND_API_KEY", "re_placeholder"), "Content-Type": "application/json",
               "User-Agent": "reportes-marketing-ges/1.0"}  # sin User-Agent propio Cloudflare responde 403 (1010)
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(payload).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r).get("id")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Resend respondió {e.code}: {e.read().decode(errors='replace')[:300]}")
