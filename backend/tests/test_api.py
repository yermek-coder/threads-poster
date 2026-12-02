from datetime import timedelta

from app.db import utcnow


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def test_health_is_public(client):
    assert client.get("/api/health").json() == {"ok": True}


def test_guard_and_login(client):
    assert client.get("/api/posts").status_code == 401
    assert client.get("/api/accounts").status_code == 401
    assert client.get("/api/me").json() == {"authenticated": False}
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    r = client.post("/api/login", json={"password": "test-pass"})
    assert r.status_code == 200
    assert "httponly" in r.headers["set-cookie"].lower()
    assert client.get("/api/me").json() == {"authenticated": True}
    assert client.get("/api/posts").status_code == 200
    client.post("/api/logout")
    assert client.get("/api/posts").status_code == 401


def test_forged_cookie_rejected(client):
    client.cookies.set("session", "ok.forged.sig")
    assert client.get("/api/posts").status_code == 401


def test_login_rate_limit(client):
    h = {"X-Forwarded-For": "1.2.3.4, 10.0.0.1"}
    for _ in range(10):
        assert client.post("/api/login", json={"password": "x"}, headers=h).status_code == 401
    assert client.post("/api/login", json={"password": "test-pass"}, headers=h).status_code == 429
    other = {"X-Forwarded-For": "5.6.7.8"}
    assert client.post("/api/login", json={"password": "test-pass"}, headers=other).status_code == 200


def test_meta_stubs_public(client):
    assert client.post("/api/meta/uninstall", data={"signed_request": "x"}).status_code == 200
    assert client.post("/api/meta/delete").status_code == 200


def test_bulk_validation_returns_indices(authed, account):
    future = iso(utcnow() + timedelta(hours=1))
    payload = {"posts": [
        {"account_id": account.id, "text": "ok", "scheduled_at": future},
        {"account_id": account.id, "text": "x" * 501, "scheduled_at": future},
        {"account_id": account.id, "text": "past", "scheduled_at": iso(utcnow() - timedelta(minutes=5))},
        {"account_id": 999, "text": "no acc", "scheduled_at": future},
        {"account_id": account.id, "text": "   ", "scheduled_at": "garbage"},
    ]}
    r = authed.post("/api/posts/bulk", json=payload)
    assert r.status_code == 422
    errs = r.json()["errors"]
    assert [e["index"] for e in errs] == [1, 2, 3, 4]
    assert authed.get("/api/posts").json()["total"] == 0  # nothing created


def test_bulk_create_and_list(authed, account):
    t1, t2 = utcnow() + timedelta(hours=2), utcnow() + timedelta(hours=1)
    r = authed.post("/api/posts/bulk", json={"posts": [
        {"account_id": account.id, "text": "later", "scheduled_at": iso(t1)},
        {"account_id": str(account.id), "text": "sooner", "scheduled_at": iso(t2)},
    ]})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len({p["batch_id"] for p in items}) == 1
    assert items[0]["scheduled_at"].endswith("Z")
    lst = authed.get("/api/posts?status=scheduled").json()
    assert [p["text"] for p in lst["items"]] == ["sooner", "later"]
    assert lst["items"][0]["account_username"] == "alice"

    pid = lst["items"][0]["id"]
    assert authed.post(f"/api/posts/{pid}/cancel").json()["status"] == "canceled"
    p = authed.patch(f"/api/posts/{pid}", json={"text": "edited"}).json()
    assert p["status"] == "scheduled" and p["text"] == "edited" and p["attempts"] == 0
    assert authed.delete(f"/api/posts/{pid}").status_code == 200

    acc = authed.get("/api/accounts").json()[0]
    assert acc["stats"]["scheduled"] == 1
    assert authed.delete(f"/api/accounts/{account.id}").status_code == 200
    remaining = authed.get("/api/posts").json()["items"]
    assert remaining[0]["status"] == "canceled" and remaining[0]["account_id"] is None
