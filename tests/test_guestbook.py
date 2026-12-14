def sign(client, **kw):
    data = {"name": "Ana", "message": "Hola, linda página.", "human": "7"}
    data.update(kw)
    return client.post("/api/guestbook", json=data)


def test_sign_goes_to_pending_and_is_hidden(client, env):
    r = sign(client, website="ana.cl")
    assert r.status_code == 200 and r.json()["ok"]
    row = env.cms.conn.execute("SELECT * FROM guestbook_entry").fetchone()
    assert row["status"] == "pending" and row["website"] == "https://ana.cl"
    assert client.get("/api/guestbook").json()["items"] == []


def test_approved_are_listed_newest_first(client, env):
    sign(client, name="A")
    sign(client, name="B")
    env.cms.conn.execute("UPDATE guestbook_entry SET status='approved', reply='gracias' WHERE name='B'")
    env.cms.conn.execute("UPDATE guestbook_entry SET status='approved' WHERE name='A'")
    body = client.get("/api/guestbook").json()
    assert [i["name"] for i in body["items"]] == ["B", "A"]
    assert body["items"][0]["reply"] == "gracias"
    assert body["pages"] == 1 and body["total"] == 2


def test_validation(client):
    assert sign(client, human="8").status_code == 400
    assert sign(client, name="  ").json()["error"] == "name"
    assert sign(client, message="x" * 501).json()["error"] == "message"
    assert sign(client, website="no es url").json()["error"] == "website"


def test_honeypot_does_not_store(client, env):
    assert sign(client, company="spam inc").json()["ok"]
    assert env.cms.conn.execute("SELECT COUNT(*) FROM guestbook_entry").fetchone()[0] == 0


def test_rate_limit(client):
    for _ in range(3):
        assert sign(client).status_code == 200
    assert sign(client).status_code == 429


def test_spam_flag(client, env):
    sign(client, message="compra http://a.com http://b.com y casino")
    row = env.cms.conn.execute("SELECT flag, link_count FROM guestbook_entry").fetchone()
    assert row["flag"].startswith("PARECE SPAM") and row["link_count"] == 2


def test_notify_owner(client, env):
    env.GUESTBOOK_NOTIFY_TO = "yo@example.com"
    sign(client)
    assert env.EMAIL.sent[0]["to"] == "yo@example.com"
