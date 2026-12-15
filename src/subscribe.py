"""Newsletter, parte publica: suscribirse (con doble confirmacion),
confirmar y darse de baja.

El envio de cada newsletter se hace desde el CMS (detras de Cloudflare Access).
Los enlaces de confirmar y de baja que van en los correos apuntan aqui, a
api.javierfuenzam.com, y responden con una pagina HTML minima.
"""

import re
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

import db
import mailer
from common import ago_iso, client_ip_hash, env_str, html_escape, now_iso

router = APIRouter()

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
RATE_LIMIT = 5            # suscripciones por IP
RATE_WINDOW_MIN = 60
RESEND_AFTER_MIN = 10     # no reenviar la confirmacion antes de esto
CONFIRM_MAX_24H = 3       # tope de confirmaciones por direccion en 24 h (API-09)
CONFIRM_LINK_DAYS = 7     # el enlace de confirmacion vence a los 7 dias (API-11)

OK_MESSAGE = "Listo. Te mandé un correo para confirmar la suscripción."


class Subscribe(BaseModel):
    email: str | None = None
    company: str | None = None   # honeypot


def api_base(env):
    return env_str(env, "API_BASE", "https://api.javierfuenzam.com").rstrip("/")


def site_base(env):
    return env_str(env, "SITE_BASE", "https://javierfuenzam.com").rstrip("/")


def confirm_url(env, token):
    return f"{api_base(env)}/api/newsletter/confirm?token={token}"


def unsubscribe_url(env, token):
    return f"{api_base(env)}/api/newsletter/unsubscribe?token={token}"


# --- paginas HTML ---------------------------------------------------------------

def _page(env, title, body_html, status=200):
    site = html_escape(site_base(env))
    html = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<title>{html_escape(title)} — javierfuenzam.com</title>
<style>
body{{margin:0;background:#fff;color:#000;font-family:ui-monospace,'Courier New',monospace;font-size:16px;line-height:1.6}}
nav{{border-bottom:2px solid #000;padding:12px 24px}}
main{{max-width:640px;margin:0 auto;padding:40px 24px}}
h1{{font-size:40px;line-height:1.05;letter-spacing:-0.05em;margin:0 0 16px}}
h1 span{{color:#E00000}}
a{{color:#000;text-underline-offset:3px}}a:hover{{color:#fff;background:#E00000}}
button{{font:inherit;font-weight:700;cursor:pointer;background:#000;color:#fff;border:2px solid #000;padding:12px 20px;min-height:48px}}
</style></head>
<body><nav><a href="{site}" style="font-weight:700;text-decoration:none">javierfuenzam.com</a></nav>
<main><h1>{html_escape(title)}<span>_</span></h1>{body_html}</main></body></html>"""
    return HTMLResponse(html, status_code=status)


def _back(env):
    return f'<p><a href="{html_escape(site_base(env))}">← volver a la página</a></p>'


# --- correo de confirmacion -------------------------------------------------------

def confirmation_email(env, token):
    url = confirm_url(env, token)
    site = site_base(env)
    host = site.split("://", 1)[-1]
    u = html_escape(url)
    html = f"""<!doctype html><html lang="es"><head><meta charset="utf-8"></head>
<body style="margin:0;padding:0;background:#EEEEEE">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#EEEEEE">
<tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="560" cellpadding="0" cellspacing="0" style="width:100%;max-width:560px;background:#FFFFFF;border:2px solid #000000;font-family:ui-monospace,'Courier New',monospace;color:#000000;font-size:16px;line-height:1.55">
<tr><td style="padding:14px 24px;border-bottom:2px solid #000000;font-size:14px"><strong>{html_escape(host)}</strong></td></tr>
<tr><td style="padding:24px">
<h1 style="margin:0 0 12px;font-size:28px;line-height:1.1;letter-spacing:-0.04em">Confirma tu suscripción<span style="color:#E00000">_</span></h1>
<p style="margin:0 0 20px">Alguien (ojalá tú) pidió recibir un correo cada vez que publico algo en {html_escape(host)}. Para confirmarlo:</p>
<a href="{u}" style="display:inline-block;background:#E00000;color:#FFFFFF;text-decoration:none;font-weight:700;padding:12px 18px">confirmar suscripción →</a>
<p style="margin:20px 0 0;font-size:13px">Si no fuiste tú, ignora este correo y no te llegará nada más.</p>
<p style="margin:12px 0 0">— Javier</p>
</td></tr></table>
</td></tr></table></body></html>"""
    text = (f"Confirma tu suscripción\n\n"
            f"Alguien (ojalá tú) pidió recibir un correo cada vez que publico algo en {host}.\n"
            f"Para confirmarlo abre este enlace:\n{url}\n\n"
            f"Si no fuiste tú, ignora este correo y no te llegará nada más.\n\n— Javier\n")
    return "Confirma tu suscripción a javierfuenzam.com", html, text


async def _send_confirmation(env, subscriber_id, token, email):
    """Manda la confirmacion, salvo que esa direccion ya haya recibido CONFIRM_MAX_24H en
    las ultimas 24 h (API-09 en docs/seguridad.md). Si no se manda, no se avisa: la
    respuesta al visitante es la misma de siempre, asi no se revela nada."""
    enviadas = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM newsletter_confirm_log WHERE subscriber_id = ? AND sent_at > ?"
    ).bind(subscriber_id, ago_iso(hours=24)).first())
    if enviadas and enviadas["n"] >= CONFIRM_MAX_24H:
        return
    subject, html, text = confirmation_email(env, token)
    await mailer.send(env, to=email, subject=subject, html=html, text=text)
    ahora = now_iso()
    await env.cms.prepare(
        "INSERT INTO newsletter_confirm_log (subscriber_id, sent_at) VALUES (?, ?)"
    ).bind(subscriber_id, ahora).run()
    await env.cms.prepare(
        "UPDATE subscriber SET confirm_sent_at = ? WHERE id = ?"
    ).bind(ahora, subscriber_id).run()


# --- endpoints ------------------------------------------------------------------

@router.post("/api/newsletter/subscribe")
async def subscribe(request: Request, data: Subscribe):
    env = request.scope["env"]
    if (data.company or "").strip():
        return {"ok": True, "message": OK_MESSAGE}

    email = (data.email or "").strip().lower()
    if len(email) > 254 or not _EMAIL_RE.match(email):
        return JSONResponse({"ok": False, "error": "email",
                             "message": "Ese correo no parece válido."}, status_code=400)

    ip_hash = client_ip_hash(request, env)
    recent = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM subscriber WHERE ip_hash = ? AND created_at >= ?"
    ).bind(ip_hash, ago_iso(minutes=RATE_WINDOW_MIN)).first())
    if recent and recent["n"] >= RATE_LIMIT:
        return JSONResponse({"ok": False, "error": "rate_limit",
                             "message": "Demasiados intentos. Prueba más tarde."}, status_code=429)

    row = db._to_dict(await env.cms.prepare(
        "SELECT id, status, token, confirm_sent_at FROM subscriber WHERE email = ?"
    ).bind(email).first())

    try:
        if row is None:
            token = secrets.token_urlsafe(24)
            await env.cms.prepare(
                "INSERT INTO subscriber (email, token, ip_hash, created_at) VALUES (?, ?, ?, ?)"
            ).bind(email, token, ip_hash, now_iso()).run()
            new = db._to_dict(await env.cms.prepare(
                "SELECT id FROM subscriber WHERE email = ?").bind(email).first())
            await _send_confirmation(env, new["id"], token, email)
        elif row["status"] == "active":
            pass  # ya suscrito: misma respuesta, no revelamos nada
        elif row["status"] == "pending":
            if not row.get("confirm_sent_at") or row["confirm_sent_at"] < ago_iso(minutes=RESEND_AFTER_MIN):
                await _send_confirmation(env, row["id"], row["token"], email)
        else:  # unsubscribed: vuelve a pending con token nuevo
            token = secrets.token_urlsafe(24)
            await env.cms.prepare(
                "UPDATE subscriber SET status = 'pending', token = ?, unsubscribed_at = NULL, "
                "ip_hash = ? WHERE id = ?"
            ).bind(token, ip_hash, row["id"]).run()
            await _send_confirmation(env, row["id"], token, email)
    except mailer.SendError as e:
        print(f"newsletter: confirmacion no enviada ({e.code})")
        return JSONResponse({"ok": False, "error": "send",
                             "message": "No pude mandar el correo de confirmación. Prueba más tarde."},
                            status_code=502)

    return {"ok": True, "message": OK_MESSAGE}


def _invalid_link(env):
    return _page(env, "Enlace no válido",
                 "<p>Este enlace no sirve o ya expiró. Puedes suscribirte de nuevo desde la página.</p>"
                 + _back(env), status=404)


@router.get("/api/newsletter/confirm", response_class=HTMLResponse)
async def confirm_page(request: Request, token: str = ""):
    """Pagina con un boton. No confirma con GET (API-03 en docs/seguridad.md): los filtros
    de seguridad del correo (Safe Links, Mimecast...) abren los enlaces solos y dejarian
    suscrita a gente que no hizo nada, con lo que el doble opt-in no probaria nada."""
    env = request.scope["env"]
    row = db._to_dict(await env.cms.prepare(
        "SELECT status FROM subscriber WHERE token = ?").bind(token).first()) if token else None
    if row is None:
        return _invalid_link(env)
    if row["status"] == "active":
        return _page(env, "Suscripción confirmada",
                     "<p>Tu suscripción ya estaba confirmada.</p>" + _back(env))
    action = html_escape(confirm_url(env, token))
    return _page(env, "Confirmar suscripción",
                 '<p>Un clic más: confirma que quieres recibir un correo cada vez que publico algo.</p>'
                 f'<form method="post" action="{action}"><button type="submit">confirmar suscripción</button></form>'
                 + _back(env))


@router.post("/api/newsletter/confirm", response_class=HTMLResponse)
async def confirm(request: Request, token: str = ""):
    env = request.scope["env"]
    row = db._to_dict(await env.cms.prepare(
        "SELECT id, status, created_at, confirm_sent_at FROM subscriber WHERE token = ?"
    ).bind(token).first()) if token else None
    if row is None:
        return _invalid_link(env)
    if row["status"] != "active":
        enviado = row.get("confirm_sent_at") or row.get("created_at")
        if enviado and enviado < ago_iso(days=CONFIRM_LINK_DAYS):
            # Venció: la fila queda como esta y la persona vuelve a suscribirse.
            return _page(env, "Enlace vencido",
                         "<p>Este enlace venció. Suscríbete de nuevo desde la página y te mando uno nuevo.</p>"
                         + _back(env), status=410)
        await env.cms.prepare(
            "UPDATE subscriber SET status = 'active', confirmed_at = ?, unsubscribed_at = NULL WHERE id = ?"
        ).bind(now_iso(), row["id"]).run()
    return _page(env, "Suscripción confirmada",
                 "<p>Listo. Te escribo solo cuando publique algo nuevo. "
                 "Cada correo trae un enlace para darte de baja.</p>" + _back(env))


@router.get("/api/newsletter/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(request: Request, token: str = ""):
    """Pagina con un boton. No damos de baja con GET: los filtros de correo
    abren los enlaces solos y darian de baja a la gente sin querer."""
    env = request.scope["env"]
    row = db._to_dict(await env.cms.prepare(
        "SELECT status FROM subscriber WHERE token = ?").bind(token).first()) if token else None
    if row is None:
        return _page(env, "Enlace no válido", "<p>Este enlace no sirve.</p>" + _back(env), status=404)
    if row["status"] == "unsubscribed":
        return _page(env, "Ya no estás suscrito", "<p>No te llegarán más correos.</p>" + _back(env))
    action = html_escape(unsubscribe_url(env, token))
    return _page(env, "Darte de baja",
                 f'<p>¿Dejar de recibir un correo cada vez que publico algo?</p>'
                 f'<form method="post" action="{action}"><button type="submit">darme de baja</button></form>'
                 + _back(env))


@router.post("/api/newsletter/unsubscribe")
async def unsubscribe(request: Request, token: str = ""):
    """Baja en un clic. Lo usa el boton de la pagina y tambien Gmail/Yahoo
    via List-Unsubscribe-Post (RFC 8058)."""
    env = request.scope["env"]
    row = db._to_dict(await env.cms.prepare(
        "SELECT id, status FROM subscriber WHERE token = ?").bind(token).first()) if token else None
    if row is None:
        return _page(env, "Enlace no válido", "<p>Este enlace no sirve.</p>" + _back(env), status=404)
    if row["status"] != "unsubscribed":
        await env.cms.prepare(
            "UPDATE subscriber SET status = 'unsubscribed', unsubscribed_at = ? WHERE id = ?"
        ).bind(now_iso(), row["id"]).run()
        await env.cms.prepare(
            "UPDATE newsletter_delivery SET status = 'skipped' WHERE subscriber_id = ? AND status = 'pending'"
        ).bind(row["id"]).run()
    return _page(env, "Te diste de baja", "<p>Listo. No te llegarán más correos.</p>" + _back(env))
