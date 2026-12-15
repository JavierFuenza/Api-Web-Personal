"""Lecturas publicas de lo que se publica desde la app movil del CMS.

  GET /api/ahora               lineas vigentes de /ahora y su fecha
  GET /api/notes?limit&offset  notas cortas publicadas, la mas nueva primero
  GET /api/site                textos fijos del sitio editados en el CMS

Las tablas `note`, `ahora_snapshot` y `site_text` las crea el CMS (src/app_db.py).
Si todavia no existen, se responde vacio en vez de 500.
"""

import json
from typing import Annotated

from fastapi import APIRouter, Query, Request

from db import _to_dict, _to_list

router = APIRouter()

_SQL_AHORA = "SELECT lines, created_at FROM ahora_snapshot ORDER BY id DESC LIMIT 1"

_SQL_SITE = "SELECT key, value, updated_at FROM site_text"

_SQL_NOTES = """
SELECT id, body, file_path, width, height, published_at
FROM note
WHERE status = 'published'
ORDER BY published_at DESC, id DESC
LIMIT ? OFFSET ?
"""


def _media_url(env, file_path):
    return f"{env.R2_PUBLIC_BASE}/{file_path}" if file_path else None


@router.get("/api/ahora")
async def get_ahora(request: Request):
    env = request.scope["env"]
    try:
        row = _to_dict(await env.cms.prepare(_SQL_AHORA).first())
    except Exception:
        row = None
    if not row:
        return {"lines": [], "updated_at": None}
    return {"lines": json.loads(row["lines"]), "updated_at": row["created_at"]}


@router.get("/api/notes")
async def get_notes(request: Request, limit: int = 20, offset: Annotated[int, Query(le=1_000_000)] = 0):
    env = request.scope["env"]
    limit = max(1, min(limit, 100))
    try:
        rows = _to_list(await env.cms.prepare(_SQL_NOTES).bind(limit, max(0, offset)).all())
    except Exception:
        return []
    return [
        {
            "id": r["id"],
            "body": r["body"],
            "url": _media_url(env, r.get("file_path")),
            "width": r["width"],
            "height": r["height"],
            "published_at": r["published_at"],
        }
        for r in rows
    ]


@router.get("/api/site")
async def get_site(request: Request):
    """{bloque: {...campos, updated_at}}: perfil, fijado, me_gusta, sitios,
    otras_paginas, ahora. Un bloque que falta significa "usar el texto del HTML"."""
    env = request.scope["env"]
    try:
        rows = _to_list(await env.cms.prepare(_SQL_SITE).all())
    except Exception:
        return {}
    out = {}
    for r in rows:
        try:
            value = json.loads(r["value"])
        except ValueError:
            continue
        if isinstance(value, dict):
            out[r["key"]] = {**value, "updated_at": r["updated_at"]}
    return out
