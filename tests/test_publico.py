"""Lecturas publicas que usa el rediseño del sitio: listas de fotos y escritos,
/api/ahora y /api/notes."""

import json

from conftest import APP_SCHEMA


def _entry(env, **kw):
    cols = ", ".join(kw)
    marks = ", ".join("?" for _ in kw)
    cur = env.cms.conn.execute(f"INSERT INTO entry ({cols}) VALUES ({marks})", tuple(kw.values()))
    env.cms.conn.commit()
    return cur.lastrowid


def _tag(env, entry_id, name):
    env.cms.conn.execute("INSERT OR IGNORE INTO tag (name) VALUES (?)", (name,))
    tag_id = env.cms.conn.execute("SELECT id FROM tag WHERE name = ?", (name,)).fetchone()["id"]
    env.cms.conn.execute("INSERT INTO entry_tag (entry_id, tag_id) VALUES (?, ?)", (entry_id, tag_id))
    env.cms.conn.commit()


def test_photos_include_upload_dates_and_album_id(client, env):
    env.cms.conn.execute("INSERT INTO album (name) VALUES ('Rollo 1')")
    _entry(env, type="photo", title="Bici", slug="bici", file_path="bici.jpg", status="published",
           album_id=1, taken_at="2023-05-01", created_at="2026-12-01T10:00:00",
           published_at="2026-12-02T10:00:00")
    foto = client.get("/api/photos").json()[0]
    assert foto["album_id"] == 1 and foto["album_name"] == "Rollo 1"
    assert foto["created_at"] == "2026-12-01T10:00:00"
    assert foto["published_at"] == "2026-12-02T10:00:00"
    assert foto["taken_at"] == "2023-05-01"


def test_posts_have_tags_reading_time_and_sort_without_published_at(client, env):
    viejo = _entry(env, type="post", title="Viejo", slug="viejo", body="hola " * 450,
                   status="published", created_at="2026-01-01T00:00:00",
                   published_at="2026-01-02T00:00:00")
    _tag(env, viejo, "fotos")
    _tag(env, viejo, "vida")
    _entry(env, type="post", title="Sin fecha", slug="sin-fecha", body="## Hola\n\n**corto**",
           status="published", created_at="2026-06-01T00:00:00")
    _entry(env, type="post", title="Borrador", slug="borrador", body="x", status="draft",
           created_at="2026-12-01T00:00:00")

    posts = client.get("/api/posts").json()
    assert [p["slug"] for p in posts] == ["sin-fecha", "viejo"]
    sin_fecha, viejo_json = posts
    assert sin_fecha["published_at"] is None and sin_fecha["created_at"] == "2026-06-01T00:00:00"
    assert sin_fecha["tags"] == [] and sin_fecha["reading_time"] == 1
    assert sorted(viejo_json["tags"]) == ["fotos", "vida"]
    assert viejo_json["reading_time"] == 2  # 450 palabras / 200 por minuto


def test_ahora_and_notes_empty_when_cms_tables_missing(client):
    assert client.get("/api/ahora").json() == {"lines": [], "updated_at": None}
    assert client.get("/api/notes").json() == []


def test_ahora_and_notes_from_cms_tables(client, env):
    env.cms.conn.executescript(APP_SCHEMA)
    env.cms.conn.execute("INSERT INTO ahora_snapshot (lines, created_at) VALUES (?, ?)",
                         (json.dumps(["leyendo", "revelando"]), "2026-12-01T00:00:00"))
    env.cms.conn.execute("INSERT INTO ahora_snapshot (lines, created_at) VALUES (?, ?)",
                         (json.dumps(["escribiendo"]), "2026-12-10T00:00:00"))
    env.cms.conn.execute("INSERT INTO note (body, file_path, width, height, status, published_at) "
                         "VALUES ('con foto', 'n.jpg', 800, 600, 'published', '2026-12-09T00:00:00')")
    env.cms.conn.execute("INSERT INTO note (body, status, published_at) "
                         "VALUES ('borrador', 'draft', '2026-12-11T00:00:00')")
    env.cms.conn.commit()

    assert client.get("/api/ahora").json() == {"lines": ["escribiendo"], "updated_at": "2026-12-10T00:00:00"}
    notas = client.get("/api/notes").json()
    assert len(notas) == 1
    assert notas[0]["body"] == "con foto" and notas[0]["url"] == "https://media.example/n.jpg"


def test_cors_preflight_allows_post_from_the_site(client):
    r = client.options("/api/newsletter/subscribe", headers={
        "Origin": "https://javierfuenzam.com",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    })
    assert r.status_code == 200
    assert "POST" in r.headers["access-control-allow-methods"]


def test_site_empty_when_table_missing(client):
    assert client.get("/api/site").json() == {}


def test_site_returns_blocks_with_dates(client, env):
    env.cms.conn.executescript(APP_SCHEMA)
    env.cms.conn.execute("INSERT INTO site_text VALUES (?, ?, ?)",
                         ("perfil", json.dumps({"nombre": "Javier", "descripcion": "Hola"}), "2026-12-14T10:00:00"))
    env.cms.conn.execute("INSERT INTO site_text VALUES ('roto', 'no es json', '2026-12-14T10:00:00')")
    env.cms.conn.commit()
    assert client.get("/api/site").json() == {
        "perfil": {"nombre": "Javier", "descripcion": "Hola", "updated_at": "2026-12-14T10:00:00"}}


def test_excerpt_drops_all_format_marks():
    import api
    assert api._excerpt("Hoy **leí** ~~poco~~ ==mucho== y _más_.") == "Hoy leí poco mucho y más."
