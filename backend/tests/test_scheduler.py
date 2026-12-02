from datetime import timedelta

from app import scheduler
from app.db import SessionLocal, utcnow
from app.models import Account, Post
from app.threads_client import ThreadsAPIError


class FakeClient:
    def __init__(self, publish_errors=None, container_errors=None):
        self.publish_errors = list(publish_errors or [])
        self.container_errors = list(container_errors or [])
        self.containers = []
        self.reply_to = []
        self.published = []
        self._n = 0

    def create_text_container(self, uid, token, text, reply_to_id=None):
        assert token == "tok"
        if self.container_errors:
            raise self.container_errors.pop(0)
        self._n += 1
        self.containers.append(text)
        self.reply_to.append(reply_to_id)
        return f"c{self._n}"

    def publish(self, uid, token, creation_id):
        if self.publish_errors:
            raise self.publish_errors.pop(0)
        self.published.append(creation_id)
        return f"m-{creation_id}"

    def get_permalink(self, media_id, token):
        return f"https://threads.net/p/{media_id}"


def add_post(account_id, at, **kw):
    with SessionLocal() as db:
        p = Post(account_id=account_id, text=kw.pop("text", "hello"), scheduled_at=at, **kw)
        db.add(p)
        db.commit()
        return p.id


def get(pid):
    with SessionLocal() as db:
        return db.get(Post, pid)


def test_publishes_due_post_only(account):
    now = utcnow()
    due = add_post(account.id, now - timedelta(seconds=5))
    later = add_post(account.id, now + timedelta(hours=1))
    fc = FakeClient()
    assert scheduler.publish_due(now=now, client=fc) == [due]
    p = get(due)
    assert p.status == "published" and p.threads_media_id == "m-c1"
    assert p.permalink.endswith("m-c1") and p.published_at is not None
    assert get(later).status == "scheduled"


def test_one_post_per_account_per_minute(account):
    now = utcnow()
    a = add_post(account.id, now - timedelta(seconds=10))
    b = add_post(account.id, now - timedelta(seconds=10))
    fc = FakeClient()
    assert scheduler.publish_due(now=now, client=fc) == [a]
    # next tick 20s later: still within 60s of the last publish
    assert scheduler.publish_due(now=utcnow() + timedelta(seconds=20), client=fc) == []
    assert scheduler.publish_due(now=utcnow() + timedelta(seconds=61), client=fc) == [b]


def test_claim_is_atomic(account):
    now = utcnow()
    pid = add_post(account.id, now - timedelta(seconds=1), status="publishing")
    assert scheduler.publish_due(now=now, client=FakeClient()) == []
    assert get(pid).status == "publishing"


def test_retry_backoff_reuses_container_then_fails(account):
    now = utcnow()
    pid = add_post(account.id, now - timedelta(seconds=1))
    fc = FakeClient(publish_errors=[ThreadsAPIError("boom", 2)] * 3)

    scheduler.publish_due(now=now, client=fc)
    p = get(pid)
    assert (p.status, p.attempts, p.last_error, p.container_id) == ("scheduled", 1, "boom", "c1")
    assert timedelta(minutes=1, seconds=50) < p.scheduled_at - now < timedelta(minutes=2, seconds=10)

    scheduler.publish_due(now=p.scheduled_at, client=fc)
    p = get(pid)
    assert (p.status, p.attempts) == ("scheduled", 2)
    assert timedelta(minutes=3, seconds=50) < p.scheduled_at - utcnow() <= timedelta(minutes=4)

    scheduler.publish_due(now=p.scheduled_at, client=fc)
    p = get(pid)
    assert (p.status, p.attempts) == ("failed", 3)
    assert fc.containers == ["hello"]  # container created once, reused on retries


def test_fatal_error_fails_immediately(account):
    now = utcnow()
    pid = add_post(account.id, now)
    fc = FakeClient(container_errors=[ThreadsAPIError("Invalid OAuth access token", 190)])
    scheduler.publish_due(now=now, client=fc)
    p = get(pid)
    assert (p.status, p.attempts) == ("failed", 1)
    with SessionLocal() as db:
        assert db.get(Account, account.id).last_error == "Invalid OAuth access token"


def test_startup_recovery(account):
    now = utcnow()
    stuck = add_post(account.id, now - timedelta(minutes=5), status="publishing", container_id="c9")
    done = add_post(account.id, now - timedelta(minutes=5), status="publishing",
                    container_id="c8", threads_media_id="m8")
    missed = add_post(account.id, now - timedelta(hours=7))
    recent = add_post(account.id, now - timedelta(hours=5))

    scheduler.recover_on_startup(now=now)

    s = get(stuck)
    assert s.status == "scheduled" and s.container_id == "c9"
    assert get(done).status == "published"
    m = get(missed)
    assert m.status == "failed" and m.last_error == scheduler.MISSED_ERROR
    assert get(recent).status == "scheduled"

    with SessionLocal() as db:  # leave only the recovered post due
        db.get(Post, recent).status = "canceled"
        db.commit()
    fc = FakeClient()
    # recovered "done" post counts as published just now -> wait out the 60s gap
    scheduler.publish_due(now=now + timedelta(seconds=61), client=fc)
    assert get(stuck).status == "published"
    assert fc.containers == []  # reused c9
    assert fc.published == ["c9"]
