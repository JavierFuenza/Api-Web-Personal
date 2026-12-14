"""Utilidades compartidas por los endpoints de escritura publicos."""

import hashlib
from datetime import datetime, timedelta, timezone


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago_iso(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def client_ip_hash(request, env):
    """sha256(salt + ip). No guardamos la IP en claro."""
    ip = request.headers.get("cf-connecting-ip") or (
        request.client.host if request.client else "")
    salt = getattr(env, "IP_SALT", None) or "web-personal"
    return hashlib.sha256(f"{salt}:{ip}".encode()).hexdigest()


def env_str(env, name, default=""):
    value = getattr(env, name, None)
    return str(value) if value not in (None, "") else default


def html_escape(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))
