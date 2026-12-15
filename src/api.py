"""Public JSON API for the personal photo/video/post CMS.

Cloudflare Python Worker (FastAPI). Shares D1 ``cms`` and R2 ``cms_media`` with
the admin CMS. No Cloudflare Access — public. Almost everything is GET; the
only writes are signing the guestbook (guestbook.py) and subscribing to the
newsletter (subscribe.py). Moderation and sending live in the CMS.
"""

import re
from typing import Annotated

from workers import WorkerEntrypoint
import asgi
from fastapi import FastAPI, Request, HTTPException, Path, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import db
import app_public
import guestbook
import subscribe
from common import env_str

# Sin /docs, /redoc ni /openapi.json (API-08 en docs/seguridad.md): Swagger carga JS de un CDN
# y el esquema entero no tiene por que ser publico.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


# --- tope del cuerpo (API-10 en docs/seguridad.md) --------------------------------------
# POST /api/guestbook y /api/newsletter/subscribe leian y parseaban el cuerpo entero antes
# de validar los largos. Los cuerpos legitimos son de unos cientos de bytes.
MAX_BODY = 16 * 1024


class LimiteDeCuerpo:
    """Responde 413 a un POST de mas de MAX_BODY bytes. ASGI puro (no BaseHTTPMiddleware)
    para poder cortar tambien un cuerpo por partes, sin Content-Length o con uno falso:
    en ese caso se cuentan los bytes a medida que llegan."""

    def __init__(self, app, maximo=MAX_BODY):
        self.app = app
        self.maximo = maximo

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        largo = next((v for k, v in scope["headers"] if k == b"content-length"), None)
        if largo is not None and largo.isdigit() and int(largo) > self.maximo:
            resp = JSONResponse({"ok": False, "error": "too_large", "message": "Cuerpo demasiado grande."},
                                status_code=413)
            return await resp(scope, receive, send)
        recibidos = 0

        async def receive_limitado():
            nonlocal recibidos
            msg = await receive()
            if msg["type"] == "http.request":
                recibidos += len(msg.get("body", b""))
                if recibidos > self.maximo:
                    raise HTTPException(status_code=413, detail="Cuerpo demasiado grande")
            return msg

        await self.app(scope, receive_limitado, send)


app.add_middleware(LimiteDeCuerpo)


# --- origen de las escrituras (API-06 en docs/seguridad.md) ---------------------------
# Las lecturas son publicas desde cualquier origen. Las escrituras (firmar el libro,
# suscribirse) solo desde el sitio y desde la propia API (las paginas de confirmar y de
# baja mandan sus formularios con Origin = la API). Sin Origin se deja pasar: Gmail y
# Yahoo hacen la baja en un clic (RFC 8058) desde sus servidores, sin Origin. No es un
# limite de verdad (un servidor puede mandar POST sin Origin): para eso, rate limiting
# en el borde (docs/seguridad.md, seccion 7).
# El orden importa: CORSMiddleware responde el preflight él solo, asi que este
# middleware tiene que ser MÁS EXTERNO que él: en Starlette el ultimo registrado es el
# mas externo, por eso va despues de add_middleware(CORSMiddleware, ...).
# Las paginas de confirmar y de baja llevan `Referrer-Policy: no-referrer` (API-04) y con esa
# politica el navegador manda `Origin: null` en el POST de su formulario, aunque sea al mismo
# origen (comprobado en Chromium). Esos dos endpoints solo actuan con el token secreto del
# enlace, asi que ahi, y solo ahi, se acepta "null"; firmar y suscribir lo siguen rechazando.
_RUTAS_CON_TOKEN = ("/api/newsletter/confirm", "/api/newsletter/unsubscribe")


@app.middleware("http")
async def escrituras_solo_desde_el_sitio(request: Request, call_next):
    env = request.scope["env"]
    permitidos = {env_str(env, "SITE_BASE").rstrip("/"), env_str(env, "API_BASE").rstrip("/")}
    if request.url.path in _RUTAS_CON_TOKEN:
        permitidos.add("null")
    origen = request.headers.get("origin")
    preflight_post = (request.method == "OPTIONS"
                      and request.headers.get("access-control-request-method", "").upper() == "POST")
    if (request.method == "POST" or preflight_post) and origen is not None and origen not in permitidos:
        return JSONResponse({"ok": False, "error": "origin", "message": "Origen no permitido."},
                            status_code=403)
    return await call_next(request)


# --- cabeceras de seguridad (API-04 en docs/seguridad.md) -------------------------------
# Las paginas HTML de confirmar y de baja llevan el token en la URL: sin CSP, sin
# Referrer-Policy. Todo el JSON, nosniff. Va declarado el ULTIMO, o sea el mas externo:
# asi tambien llegan a los 403/413 de los middlewares de arriba.
# `_page` (subscribe.py) solo usa un <style> en linea y un formulario a la propia API.
_CSP_HTML = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
             "base-uri 'none'; frame-ancestors 'none'")


@app.middleware("http")
async def cabeceras_de_seguridad(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers.setdefault("Content-Security-Policy", _CSP_HTML)
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


app.include_router(app_public.router)
app.include_router(guestbook.router)
app.include_router(subscribe.router)


# --- limites de paginacion (API-01 en docs/seguridad.md) ------------------------------
# En SQLite `LIMIT -1` no tiene limite: sin tope, `?limit=-1` o `?limit=100000` devolvian
# toda la tabla (y D1 cobra por filas leidas). El sitio pide como maximo limit=200.
Limite = Annotated[int, Query(ge=1, le=200)]
Desplazamiento = Annotated[int, Query(ge=0, le=1_000_000)]


# --- helpers -------------------------------------------------------------------

def _env(request: Request):
    return request.scope["env"]


def _media_url(env, file_path):
    if not file_path:
        return None
    return f"{env.R2_PUBLIC_BASE}/{file_path}"


def _excerpt(body, length=200):
    """Plain-text summary from a markdown body.

    Strips common markdown syntax (sin libreria: el bundle del Worker tiene
    limite de tamano) para que el listado y el RSS no muestren `##`, `**`, etc.
    """
    if not body:
        return ""
    text = body
    # Bloques de codigo cercados ```...```
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    # Imagenes ![alt](url) -> alt  y  enlaces [texto](url) -> texto
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    # Marcadores al inicio de linea: encabezados, citas, listas
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}|>|[-*+]|\d+\.)[ \t]+", "", text)
    # Enfasis, tachado, resaltado e inline code: * _ ~ ` ==
    text = re.sub(r"[*_~`]+|==", "", text)
    # Colapsar espacios en blanco
    text = " ".join(text.split())
    if len(text) <= length:
        return text
    return text[:length].rstrip() + "…"


def _reading_time(body, words_per_minute=200):
    """Minutos de lectura estimados (minimo 1) a partir del cuerpo en markdown."""
    if not body:
        return None
    return max(1, round(len(_excerpt(body, length=10**9).split()) / words_per_minute))


MAX_TAGS = 10  # API-02: cada etiqueta es un parametro SQL y D1 admite 100 por consulta


def _parse_tags(tags):
    if not tags:
        return None
    parsed = [t.strip() for t in tags.split(",") if t.strip()]
    if len(parsed) > MAX_TAGS:
        raise HTTPException(status_code=400, detail=f"Maximo {MAX_TAGS} etiquetas")
    return parsed or None


# --- entry detail --------------------------------------------------------------

# API-12: un id fuera de rango llegaba a D1, que no lo puede representar, y respondia 500.
Id = Annotated[int, Path(ge=1, le=2**31 - 1)]


@app.get("/api/entries/{id}")
async def get_entry(id: Id, request: Request):
    env = _env(request)
    entry = await db.get_published_detail(env, id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Not found")
    entry["url"] = _media_url(env, entry.get("file_path"))
    return entry


@app.get("/api/entries/by-slug/{slug}")
async def get_entry_by_slug(slug: str, request: Request):
    env = _env(request)
    entry = await db.get_published_detail_by_slug(env, slug)
    if entry is None:
        raise HTTPException(status_code=404, detail="Not found")
    entry["url"] = _media_url(env, entry.get("file_path"))
    return entry


# --- albums --------------------------------------------------------------------

@app.get("/api/albums")
async def get_albums(request: Request):
    env = _env(request)
    overview = await db.get_albums_overview(env)

    result = []
    for a in overview["albums"]:
        result.append({
            "id": a["id"],
            "name": a["name"],
            "count": a["count"],
            "cover_url": _media_url(env, a.get("cover")),
        })

    all_row = overview["all"]
    none_row = overview["none"]
    result.append({
        "id": "all",
        "name": "Todas",
        "count": all_row["count"],
        "cover_url": _media_url(env, all_row.get("cover")),
    })
    result.append({
        "id": "none",
        "name": "Sin album",
        "count": none_row["count"],
        "cover_url": _media_url(env, none_row.get("cover")),
    })
    return result


# --- media (photos / videos) ---------------------------------------------------

def _media_item(env, row):
    return {
        "id": row["id"],
        "slug": row["slug"],
        "title": row["title"],
        "description": row["description"],
        "taken_at": row["taken_at"],
        "is_analog": row["is_analog"],
        "camera_model": row["camera_model"],
        "film_stock": row["film_stock"],
        "width": row["width"],
        "height": row["height"],
        "album_id": row.get("album_id"),
        "album_name": row.get("album_name"),
        "created_at": row.get("created_at"),
        "published_at": row.get("published_at"),
        "tags": row.get("tags", []),
        "url": _media_url(env, row.get("file_path")),
    }


async def _media_list(request, media_type, *, album, tags, date_from, date_to,
                      is_analog, camera_model, film_stock, limit, offset):
    env = _env(request)
    rows = await db.get_media(
        env, media_type,
        album=album, tags=_parse_tags(tags),
        date_from=date_from, date_to=date_to, is_analog=is_analog,
        camera_model=camera_model, film_stock=film_stock,
        limit=limit, offset=offset,
    )
    return [_media_item(env, r) for r in rows]


@app.get("/api/photos")
async def get_photos(
    request: Request,
    album: str | None = None,
    tags: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    is_analog: Annotated[int | None, Query(ge=0, le=1)] = None,
    camera_model: str | None = None,
    film_stock: str | None = None,
    limit: Limite = 24,
    offset: Desplazamiento = 0,
):
    return await _media_list(
        request, "photo",
        album=album, tags=tags, date_from=date_from, date_to=date_to,
        is_analog=is_analog, camera_model=camera_model, film_stock=film_stock,
        limit=limit, offset=offset,
    )


@app.get("/api/photos/filters")
async def get_photo_filters(request: Request, album: str | None = None):
    env = _env(request)
    return await db.get_media_facets(env, "photo", album=album)


@app.get("/api/photos/random")
async def get_random_photos(request: Request):
    env = _env(request)
    rows = await db.get_random_photos(env)
    return [
        {
            "id": r["id"],
            "slug": r["slug"],
            "title": r["title"],
            "url": _media_url(env, r.get("file_path")),
        }
        for r in rows
    ]


@app.get("/api/videos")
async def get_videos(
    request: Request,
    tags: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    is_analog: Annotated[int | None, Query(ge=0, le=1)] = None,
    camera_model: str | None = None,
    film_stock: str | None = None,
    limit: Limite = 24,
    offset: Desplazamiento = 0,
):
    return await _media_list(
        request, "video",
        album=None, tags=tags, date_from=date_from, date_to=date_to,
        is_analog=is_analog, camera_model=camera_model, film_stock=film_stock,
        limit=limit, offset=offset,
    )


@app.get("/api/videos/filters")
async def get_video_filters(request: Request):
    env = _env(request)
    return await db.get_media_facets(env, "video", album=None)


# --- posts ---------------------------------------------------------------------

@app.get("/api/posts")
async def get_posts(request: Request, limit: Limite = 200, offset: Desplazamiento = 0):
    env = _env(request)
    rows = await db.get_posts(env, limit, offset)
    return [
        {
            "id": r["id"],
            "slug": r["slug"],
            "title": r["title"],
            "published_at": r["published_at"],
            "created_at": r.get("created_at"),
            "excerpt": _excerpt(r.get("body")),
            "tags": r.get("tags", []),
            "reading_time": _reading_time(r.get("body")),
        }
        for r in rows
    ]


# --- worker entrypoint ---------------------------------------------------------

class Default(WorkerEntrypoint):
    async def fetch(self, request):
        return await asgi.fetch(app, request, self.env)
