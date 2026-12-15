"""Pruebas de seguridad de la API publica (api.javierfuenzam.com).

Los identificadores (API-01, ...) son los de docs/seguridad.md, donde estan el
detalle de cada hallazgo y como arreglarlo.

Las pruebas marcadas con `pendiente(...)` describen el comportamiento seguro que
TODAVIA NO existe: hoy fallan a proposito (xfail estricto). Cuando se arregla el
hallazgo, la prueba pasa, pytest la informa como XPASS y la corrida falla: en ese
momento se borra el marcador `pendiente` de esa prueba. La meta es cero xfail.

Las pruebas sin marcador protegen defensas que ya existen (regresiones).

    uv run --with fastapi --with httpx --with pytest pytest tests
"""

import hashlib
from types import SimpleNamespace

import pytest

from conftest import APP_SCHEMA

MARCA = "ZZ-MARCA-NO-PUBLICADA"
SITIO = "https://javierfuenzam.com"
OTRO = "https://evil.example"


def pendiente(ident, motivo):
    return pytest.mark.xfail(strict=True, reason=f"{ident} (docs/seguridad.md): {motivo}")


def firmar(client, ip="198.51.100.1", **kw):
    datos = {"name": "Ana", "message": "Hola, linda página.", "human": "7"}
    datos.update(kw)
    return client.post("/api/guestbook", json=datos, headers={"cf-connecting-ip": ip})


def suscribir(client, email, ip="198.51.100.1"):
    return client.post("/api/newsletter/subscribe", json={"email": email, "company": ""},
                       headers={"cf-connecting-ip": ip})


@pytest.fixture
def anon(env):
    """Cliente que no relanza excepciones: un 500 llega como respuesta."""
    from fastapi.testclient import TestClient
    import api

    async def app(scope, receive, send):
        scope["env"] = env
        await api.app(scope, receive, send)

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def datos(env):
    """Contenido publicado y contenido privado marcado con MARCA."""
    c = env.cms.conn
    c.executescript(APP_SCHEMA)
    c.execute("INSERT INTO album (name) VALUES ('Viaje')")
    c.execute("INSERT INTO entry (type, title, slug, status, file_path, album_id, taken_at, "
              "camera_model, film_stock, published_at) VALUES ('photo', 'Foto', 'foto-publica', "
              "'published', 'pub.jpg', 1, '2026-01-01', 'Leica', 'HP5', '2026-01-01')")
    c.execute("INSERT INTO entry (type, title, slug, status, body, published_at) "
              "VALUES ('post', 'Escrito', 'escrito-publico', 'published', 'hola', '2026-01-02')")
    for tipo, slug in (("photo", "borrador-foto"), ("post", "borrador-escrito"), ("video", "borrador-video")):
        c.execute("INSERT INTO entry (type, title, description, body, slug, status, file_path, album_id, "
                  "camera_model, film_stock, taken_at) VALUES (?, ?, ?, ?, ?, 'draft', ?, 1, ?, ?, '1990-01-01')",
                  (tipo, MARCA, MARCA, MARCA, slug, f"{MARCA}.bin", MARCA, MARCA))
    c.execute("INSERT INTO tag (name) VALUES (?)", (MARCA,))
    c.execute("INSERT INTO entry_tag (entry_id, tag_id) SELECT id, 1 FROM entry WHERE status = 'draft'")
    c.execute("INSERT INTO note (body, status, file_path) VALUES (?, 'draft', ?)", (MARCA, f"{MARCA}.jpg"))
    c.execute("INSERT INTO guestbook_entry (name, website, message, status, flag, ip_hash) "
              "VALUES (?, 'https://marca.example', ?, 'pending', ?, ?)", (MARCA, MARCA, MARCA, MARCA))
    c.execute("INSERT INTO guestbook_entry (name, message, status, flag, ip_hash) "
              "VALUES ('Aprobada', 'hola', 'approved', ?, ?)", (MARCA, MARCA))
    c.execute("INSERT INTO subscriber (email, token, status, ip_hash) VALUES (?, ?, 'active', ?)",
              (f"{MARCA.lower()}@example.com", MARCA, MARCA))
    c.commit()
    return env


# --- Datos privados nunca salen por la API ------------------------------------------------

RUTAS_GET = [
    "/api/albums", "/api/photos", "/api/photos?album=all", "/api/photos?album=none",
    "/api/photos?album=1", "/api/photos?date_from=1980-01-01", f"/api/photos?tags={MARCA}",
    f"/api/photos?camera_model={MARCA}", "/api/photos/filters", "/api/photos/filters?album=1",
    "/api/photos/random", "/api/videos", "/api/videos/filters", "/api/posts", "/api/posts?limit=50",
    "/api/notes", "/api/site", "/api/ahora", "/api/guestbook", "/api/guestbook?limit=50",
] + [f"/api/entries/{i}" for i in range(1, 7)] + [
    "/api/entries/by-slug/borrador-foto", "/api/entries/by-slug/borrador-escrito",
    "/api/entries/by-slug/borrador-video",
]


@pytest.mark.parametrize("ruta", RUTAS_GET)
def test_borradores_y_datos_privados_no_se_exponen(client, datos, ruta):
    r = client.get(ruta)
    assert r.status_code in (200, 404)
    assert MARCA not in r.text
    assert MARCA.lower() not in r.text


def test_firmas_publicas_solo_con_campos_publicos(client, datos):
    items = client.get("/api/guestbook").json()["items"]
    assert items, "debe listar la firma aprobada"
    for item in items:
        assert set(item) <= {"id", "name", "website", "website_label", "message", "reply", "created_at"}


# --- Inyeccion SQL --------------------------------------------------------------------------

INYECCIONES = ["1 OR 1=1", "x' OR '1'='1", "x') OR ('1'='1", "' UNION SELECT email, token FROM subscriber --",
               "1; DROP TABLE entry; --"]


@pytest.mark.parametrize("payload", INYECCIONES)
@pytest.mark.parametrize("param", ["album", "tags", "camera_model", "film_stock", "date_from", "date_to"])
def test_parametros_de_fotos_no_inyectan_sql(client, datos, param, payload):
    r = client.get("/api/photos", params={param: payload})
    assert r.status_code in (200, 422)
    assert MARCA not in r.text
    if param in ("album", "tags", "camera_model", "film_stock") and r.status_code == 200:
        assert r.json() == [], "un valor inventado no debe devolver fotos"
    assert datos.cms.conn.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 5


@pytest.mark.parametrize("payload", INYECCIONES)
def test_slug_no_inyecta_sql(client, datos, payload):
    r = client.get(f"/api/entries/by-slug/{payload}")
    assert r.status_code == 404
    assert MARCA not in r.text


@pytest.mark.parametrize("payload", INYECCIONES)
def test_token_del_newsletter_no_inyecta_sql(client, datos, payload):
    for metodo in (client.get, client.post):
        r = metodo("/api/newsletter/unsubscribe", params={"token": payload})
        assert r.status_code == 404
    estado = datos.cms.conn.execute("SELECT status FROM subscriber").fetchone()[0]
    assert estado == "active"


# --- Limites de tamano y de enteros (API-01, API-02, API-10, API-12) ---------------------------

def _muchas(env, n=210):
    c = env.cms.conn
    for i in range(n):
        c.execute("INSERT INTO entry (type, title, slug, status, file_path, body) VALUES "
                  "('photo', 'f', ?, 'published', 'k.jpg', NULL)", (f"f{i}",))
        c.execute("INSERT INTO entry (type, title, slug, status, file_path) VALUES "
                  "('video', 'v', ?, 'published', 'k.mp4')", (f"v{i}",))
        c.execute("INSERT INTO entry (type, title, slug, status, body) VALUES "
                  "('post', 'p', ?, 'published', 'cuerpo')", (f"p{i}",))
    c.commit()


@pytest.mark.parametrize("ruta", ["/api/photos", "/api/videos", "/api/posts"])
def test_limite_maximo_razonable_funciona(client, env, ruta):
    _muchas(env)
    assert len(client.get(f"{ruta}?limit=200").json()) == 200  # lo usa el sitio


@pytest.mark.parametrize("ruta", [
    "/api/photos?limit=-1", "/api/photos?limit=100000", "/api/videos?limit=-1", "/api/videos?limit=100000",
    "/api/posts?limit=-1", "/api/posts?limit=100000", "/api/posts",
])
def test_limit_tiene_tope(client, env, ruta):
    _muchas(env)
    r = client.get(ruta)
    assert r.status_code in (200, 422)
    if r.status_code == 200:
        assert len(r.json()) <= 200


def test_demasiadas_etiquetas_se_rechazan(client):
    tags = ",".join(f"t{i}" for i in range(150))
    assert client.get(f"/api/photos?tags={tags}").status_code in (400, 422)


ENORME = "9" * 25


@pytest.mark.parametrize("ruta", [
    f"/api/entries/{ENORME}", f"/api/photos?offset={ENORME}", f"/api/photos?limit={ENORME}",
    f"/api/photos?is_analog={ENORME}", f"/api/posts?limit=5&offset={ENORME}", f"/api/guestbook?page={ENORME}",
    f"/api/videos?offset={ENORME}",
])
def test_enteros_enormes_no_rompen_la_api(anon, ruta):
    assert anon.get(ruta).status_code in (200, 400, 404, 422)


@pytest.mark.parametrize("ruta", ["/api/guestbook", "/api/newsletter/subscribe"])
def test_cuerpo_gigante_responde_413(anon, ruta):
    cuerpo = '{"name": "a", "human": "7", "email": "a@b.cl", "message": "' + "x" * 200_000 + '"}'
    r = anon.post(ruta, content=cuerpo, headers={"content-type": "application/json"})
    assert r.status_code == 413


@pytest.mark.parametrize("ruta", ["/api/guestbook", "/api/newsletter/subscribe"])
def test_cuerpo_gigante_por_partes_responde_413(anon, ruta):
    """Sin Content-Length (Transfer-Encoding: chunked) el tope tambien aplica."""
    def partes():
        yield b'{"name": "a", "human": "7", "email": "a@b.cl", "message": "'
        for _ in range(40):
            yield b"x" * 5_000
        yield b'"}'
    r = anon.post(ruta, content=partes(), headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_paginacion_del_libro_acotada(client, env):
    for i in range(60):
        env.cms.conn.execute("INSERT INTO guestbook_entry (name, message, status) VALUES ('n', 'm', 'approved')")
    env.cms.conn.commit()
    assert len(client.get("/api/guestbook?limit=100000").json()["items"]) <= 50
    assert client.get("/api/guestbook?limit=-5&page=-3").status_code in (200, 422)


# --- Libro de visitas --------------------------------------------------------------------------

def test_aviso_al_dueno_escapa_html(client, env):
    env.GUESTBOOK_NOTIFY_TO = "dueno@example.com"
    env.GUESTBOOK_MODERATE_URL = 'https://cms.example/app/#visitas"><script>x</script>'
    r = firmar(client, name='<img src=x onerror=alert(1)>', message="<script>alert(1)</script>",
               website='https://a.cl/"onmouseover="alert(1)')
    assert r.status_code in (200, 400)
    if r.status_code == 400:  # API-07 ya arreglado: el sitio no pasa
        r = firmar(client, ip="198.51.100.2", name='<img src=x onerror=alert(1)>',
                   message="<script>alert(1)</script>")
    html = env.EMAIL.sent[-1]["html"]
    assert "<script>" not in html and "<img src=x" not in html
    assert '"onmouseover="' not in html and '"><script>' not in html
    assert "&lt;script&gt;" in html


def test_asunto_del_aviso_sin_saltos_de_linea(client, env):
    env.GUESTBOOK_NOTIFY_TO = "dueno@example.com"
    firmar(client, name="Ana\r\nBcc: victima@example.com\nX: y")
    asunto = env.EMAIL.sent[-1]["subject"]
    assert "\r" not in asunto and "\n" not in asunto


@pytest.mark.parametrize("web", ["javascript:alert(1)", "JaVaScRiPt:alert(1)//x.com", "data:text/html,<script>",
                                 "vbscript:msgbox(1)", "file:///etc/passwd", "ftp://x.com"])
def test_sitio_web_con_esquema_peligroso_se_rechaza(client, web):
    r = firmar(client, website=web)
    assert r.status_code == 400 and r.json()["error"] == "website"


@pytest.mark.parametrize("web", ['https://a.com/"><script>alert(1)</script>', "https://a.com/'onmouseover='x",
                                 "https://a.com/<b>", "https://google.com:x@evil.com", "https://a.com\\@evil.com",
                                 "https://a.com/\x00", "https://a.com/\t"])
def test_sitio_web_solo_url_limpia(client, web):
    r = firmar(client, website=web)
    assert r.status_code == 400 and r.json()["error"] == "website"


def test_limite_por_ip_no_se_salta_con_x_forwarded_for(client):
    for i in range(3):
        assert client.post("/api/guestbook", json={"name": "a", "message": "b", "human": "7"},
                           headers={"x-forwarded-for": f"10.0.0.{i}"}).status_code == 200
    r = client.post("/api/guestbook", json={"name": "a", "message": "b", "human": "7"},
                    headers={"x-forwarded-for": "10.0.0.99"})
    assert r.status_code == 429


def test_hash_de_ip_no_usa_sal_publica(client, env):
    assert getattr(env, "IP_SALT", None) is None
    ip = "203.0.113.7"
    assert firmar(client, ip=ip).status_code == 200
    guardado = env.cms.conn.execute("SELECT ip_hash FROM guestbook_entry").fetchone()[0]
    publicos = {hashlib.sha256(f"web-personal:{ip}".encode()).hexdigest(),
                hashlib.sha256(ip.encode()).hexdigest(), ip}
    assert guardado not in publicos


def test_hash_de_ip_no_guarda_la_ip(client, env):
    env.IP_SALT = "sal-secreta-de-prueba"
    firmar(client, ip="203.0.113.9")
    guardado = env.cms.conn.execute("SELECT ip_hash FROM guestbook_entry").fetchone()[0]
    assert "203.0.113.9" not in guardado and len(guardado) >= 32


# --- Newsletter --------------------------------------------------------------------------------

def test_no_revela_si_un_correo_esta_suscrito(client, env):
    nuevo = suscribir(client, "nueva@example.com", ip="198.51.100.10")
    env.cms.conn.execute("UPDATE subscriber SET status = 'active'")
    env.cms.conn.commit()
    repetido = suscribir(client, "nueva@example.com", ip="198.51.100.11")
    assert (nuevo.status_code, nuevo.json()) == (repetido.status_code, repetido.json())


def test_tokens_largos_unicos_y_rotan(client, env):
    for i in range(5):
        suscribir(client, f"t{i}@example.com", ip=f"198.51.100.{20 + i}")
    tokens = [r[0] for r in env.cms.conn.execute("SELECT token FROM subscriber")]
    assert len(set(tokens)) == 5 and all(len(t) >= 32 for t in tokens)
    t0 = tokens[0]
    client.post(f"/api/newsletter/unsubscribe?token={t0}")
    suscribir(client, "t0@example.com", ip="198.51.100.30")
    nuevo = env.cms.conn.execute("SELECT token FROM subscriber WHERE email = 't0@example.com'").fetchone()[0]
    assert nuevo != t0


@pytest.mark.parametrize("email", ["a@b.cl\r\nBcc: x@y.cl", "a@b.cl,c@d.cl", "a@b.cl\nX: y", " @b.cl",
                                   "a@b", "a" * 300 + "@b.cl"])
def test_correos_invalidos_o_con_cabeceras_se_rechazan(client, env, email):
    r = suscribir(client, email)
    assert r.status_code == 400
    assert env.EMAIL.sent == []


def test_post_solo_acepta_json(client):
    for ruta in ("/api/guestbook", "/api/newsletter/subscribe"):
        r = client.post(ruta, content='{"email": "a@b.cl", "name": "a", "message": "b", "human": "7"}',
                        headers={"content-type": "text/plain"})
        assert r.status_code in (415, 422)


def confirmar(client, token):
    """Confirma como lo hace el boton de la pagina: con POST."""
    return client.post(f"/api/newsletter/confirm?token={token}")


def test_confirmar_requiere_post(client, env):
    suscribir(client, "c@example.com")
    token = env.cms.conn.execute("SELECT token FROM subscriber").fetchone()[0]
    pagina = client.get(f"/api/newsletter/confirm?token={token}")
    assert pagina.status_code == 200 and 'method="post"' in pagina.text.lower()
    assert env.cms.conn.execute("SELECT status FROM subscriber").fetchone()[0] == "pending"
    assert client.post(f"/api/newsletter/confirm?token={token}").status_code == 200
    assert env.cms.conn.execute("SELECT status FROM subscriber").fetchone()[0] == "active"


def test_enlace_de_confirmacion_vence(client, env):
    suscribir(client, "fresco@example.com", ip="198.51.100.40")
    suscribir(client, "viejo@example.com", ip="198.51.100.41")
    env.cms.conn.execute("UPDATE subscriber SET created_at = '2020-01-01T00:00:00Z', "
                         "confirm_sent_at = '2020-01-01T00:00:00Z' WHERE email = 'viejo@example.com'")
    env.cms.conn.commit()
    tokens = dict(env.cms.conn.execute("SELECT email, token FROM subscriber").fetchall())
    confirmar(client, tokens["fresco@example.com"])
    confirmar(client, tokens["viejo@example.com"])
    estados = dict(env.cms.conn.execute("SELECT email, status FROM subscriber").fetchall())
    assert estados == {"fresco@example.com": "active", "viejo@example.com": "pending"}


def test_tope_de_confirmaciones_por_destinatario(client, env):
    for i in range(10):
        suscribir(client, "victima@example.com", ip=f"203.0.113.{i + 1}")
        env.cms.conn.execute("UPDATE subscriber SET confirm_sent_at = strftime('%Y-%m-%dT%H:%M:%SZ', "
                             "'now', '-11 minutes')")
        env.cms.conn.commit()
    enviados = [m for m in env.EMAIL.sent if m["to"] == "victima@example.com"]
    assert len(enviados) <= 3


def test_botones_de_confirmar_y_baja_mandan_origin_null(client, env):
    """Con Referrer-Policy: no-referrer (API-04) el navegador manda `Origin: null` en el POST
    del formulario de la pagina, incluso al mismo origen: esos dos botones tienen que seguir
    funcionando (API-06). Firmar y suscribir con `null` siguen rechazados."""
    suscribir(client, "n@example.com")
    token = env.cms.conn.execute("SELECT token FROM subscriber").fetchone()[0]
    r = client.post(f"/api/newsletter/confirm?token={token}", headers={"Origin": "null"})
    assert r.status_code == 200
    r = client.post(f"/api/newsletter/unsubscribe?token={token}", headers={"Origin": "null"})
    assert r.status_code == 200
    assert env.cms.conn.execute("SELECT status FROM subscriber").fetchone()[0] == "unsubscribed"
    for ruta in ("/api/guestbook", "/api/newsletter/subscribe"):
        assert client.post(ruta, json={"name": "a", "message": "b", "human": "7", "email": "a@b.cl"},
                           headers={"Origin": "null"}).status_code == 403
    # un origen ajeno real sigue sin poder usar esas rutas desde un navegador
    assert client.post(f"/api/newsletter/unsubscribe?token={token}", headers={"Origin": OTRO}).status_code == 403


# --- Navegador: CORS, origen y cabeceras (API-04, API-06) --------------------------------------

def test_cors_nunca_con_credenciales(client):
    r = client.options("/api/guestbook", headers={"Origin": OTRO, "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-credentials") != "true"


def test_lecturas_publicas_desde_cualquier_origen(client):
    r = client.get("/api/posts", headers={"Origin": OTRO})
    assert r.headers.get("access-control-allow-origin") in ("*", OTRO)


@pytest.mark.parametrize("ruta", ["/api/guestbook", "/api/newsletter/subscribe"])
def test_escrituras_solo_desde_el_sitio(client, ruta):
    pre = client.options(ruta, headers={"Origin": OTRO, "Access-Control-Request-Method": "POST",
                                        "Access-Control-Request-Headers": "content-type"})
    assert pre.headers.get("access-control-allow-origin") not in ("*", OTRO)
    r = client.post(ruta, json={"name": "a", "message": "b", "human": "7", "email": "a@b.cl"},
                    headers={"Origin": OTRO, "cf-connecting-ip": "198.51.100.60"})
    assert r.status_code == 403
    ok = client.post(ruta, json={"name": "a", "message": "b", "human": "7", "email": "a@b.cl"},
                     headers={"Origin": SITIO, "cf-connecting-ip": "198.51.100.61"})
    assert ok.status_code == 200


@pytest.mark.parametrize("ruta", ["/api/newsletter/confirm?token=x", "/api/newsletter/unsubscribe?token=x"])
def test_paginas_html_con_cabeceras_de_seguridad(client, ruta):
    h = client.get(ruta).headers
    csp = h.get("content-security-policy", "")
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert h.get("x-content-type-options") == "nosniff"
    assert h.get("referrer-policy") == "no-referrer"


def test_json_con_nosniff(client):
    assert client.get("/api/posts").headers.get("x-content-type-options") == "nosniff"


@pendiente("API-08", "FastAPI publica /docs, /redoc y /openapi.json (Swagger carga JS de un CDN)")
@pytest.mark.parametrize("ruta", ["/docs", "/redoc", "/openapi.json"])
def test_sin_documentacion_automatica(client, ruta):
    assert client.get(ruta).status_code == 404


def test_errores_internos_no_filtran_detalles(anon, env):
    class Rota:
        def prepare(self, sql):
            raise RuntimeError("D1_ERROR: no such table: secreto_interno")
    env.cms = Rota()
    r = anon.get("/api/posts")
    assert r.status_code == 500
    assert "secreto_interno" not in r.text and "Traceback" not in r.text


# --- Configuracion del repo ----------------------------------------------------------------------

def test_wrangler_sin_secretos_en_vars():
    import tomllib
    from conftest import ROOT

    conf = tomllib.loads((ROOT / "wrangler.toml").read_text())
    for nombre in conf.get("vars", {}):
        assert not any(p in nombre.upper() for p in ("TOKEN", "SECRET", "PASSWORD", "SALT", "ACCESS_KEY")), nombre


def test_unsubscribe_page_no_refleja_token_ajeno(client, env):
    """El token del formulario de baja sale de la base, no de la URL."""
    env.cms.conn.execute("INSERT INTO subscriber (email, token, status) VALUES ('x@y.cl', 'tok-valido', 'active')")
    env.cms.conn.commit()
    r = client.get('/api/newsletter/unsubscribe?token="><script>alert(1)</script>')
    assert r.status_code == 404 and "<script>alert(1)" not in r.text


def test_hash_ip_usa_cf_connecting_ip():
    import common

    req = SimpleNamespace(headers={"cf-connecting-ip": "203.0.113.5"}, client=None)
    env = SimpleNamespace(IP_SALT="s")
    otra = SimpleNamespace(headers={"cf-connecting-ip": "203.0.113.6"}, client=None)
    assert common.client_ip_hash(req, env) != common.client_ip_hash(otra, env)
