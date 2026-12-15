"""Utilidades compartidas por los endpoints de escritura publicos."""

import hashlib
import hmac
from datetime import datetime, timedelta, timezone


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago_iso(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def client_ip_hash(request, env):
    """HMAC-SHA256(secreto, ip). No guardamos la IP en claro.

    Con una sal publica (la del repo) bastaria una copia de la D1 para revertir todos
    los hashes: hay solo 2^32 IPv4 (API-05 en docs/seguridad.md). Por eso la clave es
    un secreto: IP_SALT o, si falta, EMAIL_API_TOKEN; nunca una constante.
    """
    ip = request.headers.get("cf-connecting-ip") or (
        request.client.host if request.client else "")
    clave = getattr(env, "IP_SALT", None) or getattr(env, "EMAIL_API_TOKEN", None) or ""
    if not clave:
        raise RuntimeError("falta el secreto IP_SALT")
    return hmac.new(clave.encode(), ip.encode(), hashlib.sha256).hexdigest()


def env_str(env, name, default=""):
    value = getattr(env, name, None)
    return str(value) if value not in (None, "") else default


def html_escape(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))
