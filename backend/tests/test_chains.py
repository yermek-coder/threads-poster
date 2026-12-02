from datetime import timedelta

from sqlalchemy import text

from app import scheduler
from app.db import SessionLocal, engine, init_db, utcnow
from app.models import Account
from app.threads_client import ThreadsAPIError

from test_scheduler import FakeClient, get


def make_thread(authed, account, parts=("one", "two", "three")):
    at = (utcnow() + timedelta(seconds=1)).isoformat()
    r = authed.post("/api/posts/bulk", json={"posts": [
        {"account_id": account.id, "text": parts[0], "replies": list(parts[1:]), "scheduled_at": at},
    ]})
    assert r.status_code == 200, r.text
    root = r.json()["items"][0]
    return [root["id"], *[p["id"] for p in root["replies"]]]


def tick(fc, seconds):
    return scheduler.publish_due(now=utcnow() + timedelta(seconds=seconds), client=fc)


def test_parts_reply_to_each_other_without_account_gap(authed, account):
    ids = make_thread(authed, account)
    fc = FakeClient()
    assert [tick(fc, s) for s in (5, 25, 45)] == [[i] for i in ids]
    assert fc.containers == ["one", "two", "three"]
    assert fc.reply_to == [None, "m-c1", "m-c2"]
    lst = authed.get("/api/posts").json()
    assert lst["total"] == 1
    assert [p["status"] for p in lst["items"][0]["replies"]] == ["published", "published"]


def test_failed_root_holds_replies_and_retry_continues(authed, account):
    ids = make_thread(authed, account)
    fc = FakeClient(container_errors=[ThreadsAPIError("Text too long")])
    tick(fc, 5)
    assert tick(fc, 600) == []
    assert authed.post(f"/api/posts/{ids[1]}/publish-now").status_code == 409
    assert authed.get("/api/posts?status=failed").json()["total"] == 1
    assert authed.post(f"/api/posts/{ids[0]}/publish-now").status_code == 200
    assert [tick(fc, s) for s in (5, 25, 45)] == [[i] for i in ids]


def test_cancel_cascades_and_revive_restores(authed, account):
    ids = make_thread(authed, account)
    authed.post(f"/api/posts/{ids[1]}/cancel")
    assert [get(i).status for i in ids] == ["scheduled", "canceled", "canceled"]
    later = (utcnow() + timedelta(hours=1)).isoformat()
    assert authed.patch(f"/api/posts/{ids[1]}", json={"scheduled_at": later}).status_code == 200
    assert [get(i).status for i in ids] == ["scheduled"] * 3
    assert get(ids[2]).scheduled_at == get(ids[1]).scheduled_at


def test_delete_middle_part_relinks_and_root_delete_removes_thread(authed, account):
    ids = make_thread(authed, account)
    assert authed.delete(f"/api/posts/{ids[1]}").status_code == 200
    fc = FakeClient()
    tick(fc, 5)
    assert tick(fc, 25) == [ids[2]]
    assert fc.reply_to == [None, "m-c1"]
    assert authed.delete(f"/api/posts/{ids[0]}").status_code == 409
    other = make_thread(authed, account)
    assert authed.delete(f"/api/posts/{other[0]}").status_code == 200
    assert all(get(i) is None for i in other)


def test_chain_needs_reply_scope_and_valid_parts(authed, account):
    at = (utcnow() + timedelta(hours=1)).isoformat()
    item = {"account_id": account.id, "text": "a", "replies": ["x" * 501], "scheduled_at": at}
    r = authed.post("/api/posts/bulk", json={"posts": [item]})
    assert r.status_code == 422 and "Часть 2" in r.json()["errors"][0]["error"]
    with SessionLocal() as db:
        db.get(Account, account.id).scopes = "threads_basic,threads_content_publish"
        db.commit()
    r = authed.post("/api/posts/bulk", json={"posts": [item | {"replies": ["b"]}]})
    assert r.status_code == 422 and "переподключите" in r.json()["errors"][0]["error"]


def test_old_database_is_upgraded():
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_posts_root_id"))
        conn.execute(text("ALTER TABLE posts DROP COLUMN position"))
        conn.execute(text("DROP TABLE posts"))
        conn.execute(text("CREATE TABLE posts (id INTEGER PRIMARY KEY, text TEXT)"))
        conn.execute(text("INSERT INTO posts (text) VALUES ('old')"))
    init_db()
    init_db()  # idempotent
    with engine.connect() as conn:
        assert conn.execute(text("SELECT root_id, position FROM posts")).one() == (None, 0)
