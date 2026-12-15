"""Libro de visitas: firmar (POST) y leer las firmas aprobadas (GET).

La moderacion (aprobar, responder, borrar) vive en el CMS, detras de
Cloudflare Access. Aqui solo se crean firmas en estado 'pending'.
"""

import math
import re
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import db
import mailer
from common import ago_iso, client_ip_hash, env_str, html_escape, now_iso

router = APIRouter()

MAX_NAME = 80
MAX_MESSAGE = 500
MAX_WEBSITE = 200
PAGE_SIZE = 20
# Limite por IP: firmas en la ventana de tiempo.
RATE_LIMIT = 3
RATE_WINDOW_MIN = 10

_LINK_RE = re.compile(r"(?:https?://|www\.)\S+|\b[a-z0-9-]+\.(?:com|net|org|ru|xyz|top|shop|info|biz)\b", re.I)
_SPAM_WORDS = ("casino", "viagra", "crypto", "bitcoin", "forex", "seo ", "backlink",
               "loan", "porn", "xxx", "betting", "apuestas")


class SignIn(BaseModel):
    name: str | None = None
    website: str | None = None
    message: str | None = None
    human: str | None = None       # respuesta a "¿cuánto es tres más cuatro?"
    company: str | None = None     # honeypot: invisible, los humanos lo dejan vacio


def _error(status, error, message):
    return JSONResponse({"ok": False, "error": error, "message": message}, status_code=status)


_WEBSITE_PROHIBIDOS = re.compile(r"[\s\"'<>\\]")


def normalize_website(raw):
    """Devuelve una URL http(s) valida o None. Lanza ValueError si no sirve.

    Estricta (API-07 en docs/seguridad.md): sin comillas, <, >, \\, espacios ni caracteres
    de control, sin usuario:clave@ (`https://google.com:x@evil.com` parece de google.com
    y lleva a evil.com) y con puerto numerico. Hoy el sitio y el aviso al dueno escapan
    la URL, pero no debe depender de que todo lugar que la muestre escape bien.
    Solo se recortan espacios: un tabulador o salto de linea al final es un error.
    """
    raw = (raw or "").strip(" ")
    if not raw:
        return None
    if len(raw) > MAX_WEBSITE:
        raise ValueError("La dirección de tu página es muy larga.")
    invalida = ValueError("La dirección de tu página no parece válida.")
    if _WEBSITE_PROHIBIDOS.search(raw) or any(ord(c) < 33 or ord(c) == 127 for c in raw):
        raise invalida
    if not re.match(r"^https?://", raw, re.I):
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = parsed.hostname or ""
    if parsed.scheme not in ("http", "https") or "." not in host:
        raise invalida
    if parsed.username is not None or parsed.password is not None:
        raise invalida
    try:
        parsed.port  # lanza ValueError si no es numerico o esta fuera de rango
    except ValueError:
        raise invalida
    return raw


def display_host(url):
    if not url:
        return None
    host = urlparse(url).hostname or url
    return host[4:] if host.startswith("www.") else host


def spam_flag(name, message, website):
    """Motivo para marcar la firma como sospechosa, o None."""
    text = f"{name} {message}".lower()
    links = len(_LINK_RE.findall(message or ""))
    reasons = []
    if links >= 2:
        reasons.append(f"{links} enlaces")
    if any(w in text for w in _SPAM_WORDS):
        reasons.append("palabras de spam")
    if re.search(r"[Ѐ-ӿ一-鿿]{8,}", text):
        reasons.append("alfabeto inusual")
    return ("PARECE SPAM · " + ", ".join(reasons)) if reasons else None, links


def _public_item(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "website": row.get("website"),
        "website_label": display_host(row.get("website")),
        "message": row["message"],
        "reply": row.get("reply"),
        "created_at": row["created_at"],
    }


@router.get("/api/guestbook")
async def list_guestbook(request: Request, page: Annotated[int, Query(le=100_000)] = 1, limit: int = PAGE_SIZE):
    env = request.scope["env"]
    limit = max(1, min(limit, 50))
    page = max(1, page)
    total_row = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM guestbook_entry WHERE status = 'approved'").first())
    total = total_row["n"] if total_row else 0
    res = await env.cms.prepare(
        "SELECT id, name, website, message, reply, created_at FROM guestbook_entry "
        "WHERE status = 'approved' ORDER BY id DESC LIMIT ? OFFSET ?"
    ).bind(limit, (page - 1) * limit).all()
    return {
        "items": [_public_item(r) for r in db._to_list(res)],
        "page": page,
        "pages": max(1, math.ceil(total / limit)),
        "total": total,
    }


@router.post("/api/guestbook")
async def sign_guestbook(request: Request, data: SignIn):
    env = request.scope["env"]

    # Honeypot: respondemos como si todo fuera bien, sin guardar nada.
    if (data.company or "").strip():
        return {"ok": True, "message": "Gracias. Tu mensaje aparece después de que lo lea."}

    answer = env_str(env, "GUESTBOOK_ANSWER", "7")
    human = (data.human or "").strip().lower()
    if human not in (answer.lower(), "siete" if answer == "7" else answer.lower()):
        return _error(400, "human", "La respuesta a la pregunta contra el spam no es correcta.")

    name = " ".join((data.name or "").split())
    message = (data.message or "").strip().replace("\r\n", "\n")
    if not name:
        return _error(400, "name", "Falta tu nombre.")
    if len(name) > MAX_NAME:
        return _error(400, "name", f"El nombre puede tener hasta {MAX_NAME} caracteres.")
    if not message:
        return _error(400, "message", "Falta el mensaje.")
    if len(message) > MAX_MESSAGE:
        return _error(400, "message", f"El mensaje puede tener hasta {MAX_MESSAGE} caracteres.")
    try:
        website = normalize_website(data.website)
    except ValueError as e:
        return _error(400, "website", str(e))

    ip_hash = client_ip_hash(request, env)
    recent = db._to_dict(await env.cms.prepare(
        "SELECT COUNT(*) AS n FROM guestbook_entry WHERE ip_hash = ? AND created_at >= ?"
    ).bind(ip_hash, ago_iso(minutes=RATE_WINDOW_MIN)).first())
    if recent and recent["n"] >= RATE_LIMIT:
        return _error(429, "rate_limit", "Ya firmaste hace poco. Prueba de nuevo en unos minutos.")

    flag, links = spam_flag(name, message, website)
    await env.cms.prepare(
        "INSERT INTO guestbook_entry (name, website, message, flag, link_count, ip_hash, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)"
    ).bind(name, website, message, flag, links, ip_hash, now_iso()).run()

    await _notify_owner(env, name, website, message, flag)
    return {"ok": True, "message": "Gracias. Tu mensaje aparece después de que lo lea."}


async def _notify_owner(env, name, website, message, flag):
    """Aviso opcional a Javier (GUESTBOOK_NOTIFY_TO). Nunca rompe la firma."""
    to = env_str(env, "GUESTBOOK_NOTIFY_TO")
    if not to or not mailer.configured(env):
        return
    moderate_url = env_str(env, "GUESTBOOK_MODERATE_URL")
    subject = f"Nueva firma en el libro de visitas: {name}"
    if flag:
        subject = f"[{flag}] " + subject
    text = f"{name}{' · ' + website if website else ''}\n\n{message}\n"
    if moderate_url:
        text += f"\nModerar: {moderate_url}\n"
    html = (
        '<div style="font-family:ui-monospace,\'Courier New\',monospace;font-size:15px;color:#000">'
        f"<p><strong>{html_escape(name)}</strong>"
        f"{' · ' + html_escape(website) if website else ''}</p>"
        f'<p style="font-family:Georgia,serif;font-size:17px;white-space:pre-wrap">{html_escape(message)}</p>'
        + (f'<p><a href="{html_escape(moderate_url)}" style="color:#000">moderar →</a></p>' if moderate_url else "")
        + "</div>"
    )
    try:
        await mailer.send(env, to=to, subject=subject, html=html, text=text)
    except Exception:
        pass
