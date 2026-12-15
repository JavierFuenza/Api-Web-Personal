def token_of(env, email):
    return env.cms.conn.execute("SELECT token FROM subscriber WHERE email=?", (email,)).fetchone()[0]


def status_of(env, email):
    return env.cms.conn.execute("SELECT status FROM subscriber WHERE email=?", (email,)).fetchone()[0]


def test_double_opt_in_flow(client, env):
    r = client.post("/api/newsletter/subscribe", json={"email": "Ana@Example.com "})
    assert r.status_code == 200
    assert status_of(env, "ana@example.com") == "pending"
    msg = env.EMAIL.sent[0]
    tok = token_of(env, "ana@example.com")
    assert msg["to"] == "ana@example.com" and tok in msg["html"] and tok in msg["text"]
    assert msg["from"] == {"address": "newsletter@javierfuenzam.com", "name": "Javier Fuenzalida"}

    r = client.post(f"/api/newsletter/confirm?token={tok}")  # el boton de la pagina (API-03)
    assert r.status_code == 200 and "confirmada" in r.text
    assert status_of(env, "ana@example.com") == "active"

    # Ya activo: misma respuesta y ningun correo nuevo.
    client.post("/api/newsletter/subscribe", json={"email": "ana@example.com"})
    assert len(env.EMAIL.sent) == 1


def test_unsubscribe_needs_post(client, env):
    client.post("/api/newsletter/subscribe", json={"email": "b@example.com"})
    tok = token_of(env, "b@example.com")
    client.post(f"/api/newsletter/confirm?token={tok}")
    page = client.get(f"/api/newsletter/unsubscribe?token={tok}")
    assert "<form" in page.text and status_of(env, "b@example.com") == "active"
    r = client.post(f"/api/newsletter/unsubscribe?token={tok}", data={"List-Unsubscribe": "One-Click"})
    assert r.status_code == 200 and status_of(env, "b@example.com") == "unsubscribed"

    # Volver a suscribirse rota el token y pide confirmar otra vez.
    client.post("/api/newsletter/subscribe", json={"email": "b@example.com"})
    assert status_of(env, "b@example.com") == "pending" and token_of(env, "b@example.com") != tok


def test_bad_inputs(client, env):
    assert client.post("/api/newsletter/subscribe", json={"email": "nope"}).status_code == 400
    assert client.get("/api/newsletter/confirm?token=xxx").status_code == 404
    assert client.post("/api/newsletter/subscribe", json={"email": "c@example.com", "company": "x"}).json()["ok"]
    assert env.cms.conn.execute("SELECT COUNT(*) FROM subscriber").fetchone()[0] == 0


def test_send_failure_reports_502(client, env):
    env.EMAIL.fail_with = "E_RECIPIENT_PLAN_RESTRICTED"
    r = client.post("/api/newsletter/subscribe", json={"email": "d@example.com"})
    assert r.status_code == 502


def test_cors_allows_post(client):
    r = client.options("/api/guestbook", headers={
        "Origin": "https://javierfuenzam.com", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type"})
    assert r.status_code == 200


def test_enlace_vencido_se_renueva_al_suscribirse_de_nuevo(client, env):
    """API-11: el enlace de mas de 7 dias no confirma; volver a suscribirse manda uno nuevo."""
    client.post("/api/newsletter/subscribe", json={"email": "v@example.com"})
    tok = token_of(env, "v@example.com")
    env.cms.conn.execute("UPDATE subscriber SET created_at = '2020-01-01T00:00:00Z', "
                         "confirm_sent_at = '2020-01-01T00:00:00Z'")
    env.cms.conn.commit()
    r = client.post(f"/api/newsletter/confirm?token={tok}")
    assert r.status_code == 410 and "venció" in r.text
    assert status_of(env, "v@example.com") == "pending"

    client.post("/api/newsletter/subscribe", json={"email": "v@example.com"})
    assert len(env.EMAIL.sent) == 2  # reenvio: el anterior tenia mas de 10 minutos
    assert client.post(f"/api/newsletter/confirm?token={token_of(env, 'v@example.com')}").status_code == 200
    assert status_of(env, "v@example.com") == "active"
