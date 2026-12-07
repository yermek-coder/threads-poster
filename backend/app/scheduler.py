"""In-process publisher (APScheduler BackgroundScheduler). Requires exactly one uvicorn worker."""

import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import func, select, update

from .auth import decrypt_token, encrypt_token
from .chains import previous_part
from .db import SessionLocal, utcnow
from .models import Account, Post
from .parser_service import parse_due_topics
from .threads_client import ThreadsAPIError, ThreadsClient, get_threads_client

log = logging.getLogger("scheduler")

TICK_SECONDS = 20
ACCOUNT_MIN_INTERVAL = timedelta(seconds=60)
MAX_ATTEMPTS = 3
MISSED_THRESHOLD = timedelta(hours=6)
MISSED_ERROR = "пропущено время (сервер был недоступен)"
TEXT_LIMIT = 500


def is_fatal(err: ThreadsAPIError) -> bool:
    if err.code == 190:
        return True
    msg = (err.message or "").lower()
    return "too long" in msg or "character limit" in msg or "500 characters" in msg


# --- publishing -------------------------------------------------------------

def publish_due(now: datetime | None = None, client: ThreadsClient | None = None) -> list[int]:
    """One scheduler tick. Returns ids of posts it attempted (claimed)."""
    now = now or utcnow()
    client = client or get_threads_client()
    attempted: list[int] = []
    with SessionLocal() as db:
        due = db.execute(
            select(Post.id, Post.account_id)
            .where(Post.status == "scheduled", Post.scheduled_at <= now)
            .order_by(Post.scheduled_at, Post.id)
        ).all()
        used_accounts: set[int | None] = set()
        for post_id, account_id in due:
            if account_id in used_accounts:
                continue  # one post per account per tick
            post = db.get(Post, post_id)
            if post is None:
                continue
            if post.root_id is not None:
                # A continuation waits for the part it replies to, but not for the
                # per-account gap: a thread should go out as one piece.
                prev = previous_part(db, post)
                if prev is None or prev.status != "published" or not prev.threads_media_id:
                    continue
            elif account_id is not None:
                last = db.scalar(
                    select(func.max(Post.published_at)).where(Post.account_id == account_id)
                )
                if last is not None and now - last < ACCOUNT_MIN_INTERVAL:
                    continue
            claimed = db.execute(
                update(Post)
                .where(Post.id == post_id, Post.status == "scheduled", Post.scheduled_at <= now)
                .values(status="publishing", updated_at=now)
            ).rowcount
            db.commit()
            if claimed != 1:
                continue
            used_accounts.add(account_id)
            attempted.append(post_id)
            try:
                _publish_one(post_id, client)
            except Exception:  # never let one post kill the tick
                log.exception("unexpected error publishing post %s", post_id)
                _handle_failure(post_id, ThreadsAPIError("Internal error"), now=utcnow())
    return attempted


def _publish_one(post_id: int, client: ThreadsClient) -> None:
    with SessionLocal() as db:
        post = db.get(Post, post_id)
        if post is None or post.status != "publishing":
            return  # deleted/canceled after the claim
        acc = post.account
        if acc is None or not acc.is_active:
            err = ThreadsAPIError("Аккаунт отключён или удалён", 190)
        elif len(post.text) > TEXT_LIMIT:
            err = ThreadsAPIError("Text too long (> 500 characters)")
        else:
            err = None
        if err:
            _handle_failure(post_id, err)
            return
        reply_to_id = None
        if post.root_id is not None:
            prev = previous_part(db, post)
            if prev is None or not prev.threads_media_id:
                _handle_failure(post_id, ThreadsAPIError("Предыдущая часть цепочки не опубликована"))
                return
            reply_to_id = prev.threads_media_id
        token = decrypt_token(acc.access_token_enc)
        try:
            if not post.container_id:
                post.container_id = client.create_text_container(
                    acc.threads_user_id, token, post.text, reply_to_id
                )
                db.commit()
            media_id = client.publish(acc.threads_user_id, token, post.container_id)
        except ThreadsAPIError as e:
            db.rollback()
            if e.code == 190:
                acc.last_error = e.message
                db.commit()
            _handle_failure(post_id, e)
            return
        now = utcnow()
        post.threads_media_id = media_id
        post.status = "published"
        post.published_at = now
        post.last_error = None
        db.commit()
        log.info("post %s published as %s", post_id, media_id)
        try:
            post.permalink = client.get_permalink(media_id, token)
            db.commit()
        except ThreadsAPIError as e:
            log.warning("permalink for post %s failed: %s", post_id, e.message)


def _handle_failure(post_id: int, err: ThreadsAPIError, now: datetime | None = None) -> None:
    now = now or utcnow()
    with SessionLocal() as db:
        post = db.get(Post, post_id)
        # Never requeue a post that already went out (e.g. a DB error while saving the
        # permalink) or that is no longer ours: that would publish it a second time.
        if post is None or post.status != "publishing" or post.threads_media_id:
            return
        post.attempts += 1
        post.last_error = err.message
        if post.attempts < MAX_ATTEMPTS and not is_fatal(err):
            post.status = "scheduled"
            post.scheduled_at = now + timedelta(minutes=2 ** post.attempts)
        else:
            post.status = "failed"
        db.commit()
        log.warning("post %s attempt %s failed: %s -> %s", post_id, post.attempts, err, post.status)


# --- startup recovery ---------------------------------------------------------

def recover_on_startup(now: datetime | None = None) -> None:
    now = now or utcnow()
    with SessionLocal() as db:
        # Crashed after publish succeeded but before status update.
        db.execute(
            update(Post)
            .where(Post.status == "publishing", Post.threads_media_id.is_not(None))
            .values(status="published", published_at=func.coalesce(Post.published_at, now))
        )
        # Stuck mid-publish: back to queue, container_id is kept for reuse.
        n = db.execute(
            update(Post)
            .where(Post.status == "publishing", Post.threads_media_id.is_(None))
            .values(status="scheduled", updated_at=now)
        ).rowcount
        missed = db.execute(
            update(Post)
            .where(Post.status == "scheduled", Post.scheduled_at < now - MISSED_THRESHOLD)
            .values(status="failed", last_error=MISSED_ERROR, updated_at=now)
        ).rowcount
        db.commit()
    if n or missed:
        log.info("startup recovery: %s requeued, %s marked missed", n, missed)


# --- token refresh ------------------------------------------------------------

def refresh_tokens(now: datetime | None = None, client: ThreadsClient | None = None) -> None:
    now = now or utcnow()
    client = client or get_threads_client()
    with SessionLocal() as db:
        accounts = db.scalars(select(Account).where(Account.is_active.is_(True))).all()
        for acc in accounts:
            if acc.token_refreshed_at and now - acc.token_refreshed_at < timedelta(hours=24):
                continue
            if acc.token_expires_at and acc.token_expires_at - now >= timedelta(days=30):
                continue
            try:
                token, expires_in = client.refresh_token(decrypt_token(acc.access_token_enc))
            except ThreadsAPIError as e:
                acc.last_error = f"Token refresh failed: {e.message}"
                db.commit()
                log.warning("token refresh failed for account %s: %s", acc.id, e.message)
                continue
            acc.access_token_enc = encrypt_token(token)
            acc.token_refreshed_at = now
            acc.token_expires_at = now + timedelta(seconds=expires_in or 60 * 24 * 3600)
            acc.last_error = None
            db.commit()
            log.info("token refreshed for account %s", acc.id)


_scheduler: BackgroundScheduler | None = None


def start_scheduler() -> None:
    global _scheduler
    _scheduler = BackgroundScheduler(timezone=timezone.utc)
    _scheduler.add_job(publish_due, "interval", seconds=TICK_SECONDS, id="publish",
                       max_instances=1, coalesce=True)
    _scheduler.add_job(refresh_tokens, "interval", hours=24, id="refresh_tokens",
                       max_instances=1, coalesce=True,
                       next_run_time=datetime.now(timezone.utc) + timedelta(minutes=1))
    _scheduler.add_job(parse_due_topics, "interval", seconds=60, id="parse_topics",
                       max_instances=1, coalesce=True,
                       next_run_time=datetime.now(timezone.utc) + timedelta(seconds=15))
    _scheduler.start()
    log.info("scheduler started")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
