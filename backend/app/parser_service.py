"""Automated Threads post parser service: quiet hours, deduplication, Stage 1 & Stage 2."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .auth import decrypt_token
from .config import get_settings
from .db import SessionLocal, utcnow
from .deepseek_client import DeepSeekClient, DeepSeekError, get_deepseek_client
from .models import Account, ParsedPost, ParseTopic
from .parser_nlp import evaluate_stage1
from .threads_client import ThreadsAPIError, ThreadsClient, ThreadsRateLimitError, get_threads_client

log = logging.getLogger("parser.service")

MAX_AI_ATTEMPTS = 3

_topic_locks_guard = threading.Lock()
_topic_locks: dict[int, threading.Lock] = {}


def _get_topic_lock(topic_id: int) -> threading.Lock:
    with _topic_locks_guard:
        lock = _topic_locks.get(topic_id)
        if lock is None:
            lock = threading.Lock()
            _topic_locks[topic_id] = lock
        return lock


def _parse_json_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        return val if isinstance(val, list) else []
    except ValueError:
        return []


def _parse_threads_timestamp(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    elif len(s) >= 5 and (s[-5] in ("+", "-")) and s[-4:].isdigit():
        s = s[:-2] + ":" + s[-2:]
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def is_in_quiet_hours(
    quiet_start_hour: int | None,
    quiet_end_hour: int | None,
    now_utc: datetime | None = None,
    tz_name: str | None = None,
) -> bool:
    if quiet_start_hour is None or quiet_end_hour is None:
        return False
    if quiet_start_hour == quiet_end_hour:
        return False
    now_utc = now_utc or utcnow()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    tz_str = tz_name or get_settings().TZ_DISPLAY
    try:
        tz = ZoneInfo(tz_str)
    except Exception:
        tz = timezone.utc
    local_hour = now_utc.astimezone(tz).hour
    if quiet_start_hour < quiet_end_hour:
        return quiet_start_hour <= local_hour < quiet_end_hour
    # Wraps midnight (e.g. 23 -> 8)
    return local_hour >= quiet_start_hour or local_hour < quiet_end_hour


def is_running(topic_id: int) -> bool:
    return _get_topic_lock(topic_id).locked()


def _new_stats() -> dict:
    return {
        "fetched": 0,
        "skipped_seen": 0,
        "new": 0,
        "accepted": 0,
        "rejected_stage1": 0,
        "rejected_ai": 0,
        "pending": 0,
        "errors": 0,
    }


def run_topic(
    topic_id: int,
    *,
    force: bool = False,
    now: datetime | None = None,
    threads_client: ThreadsClient | None = None,
    deepseek_client: DeepSeekClient | None = None,
) -> dict:
    """Execute one parse run for a topic. Returns run stats dict."""
    lock = _get_topic_lock(topic_id)
    if not lock.acquire(blocking=force):
        return _new_stats()
    try:
        return _run_safely(
            topic_id,
            force=force,
            now=now or utcnow(),
            threads_client=threads_client or get_threads_client(),
            deepseek_client=deepseek_client or get_deepseek_client(),
        )
    finally:
        lock.release()


def start_topic_run(topic_id: int) -> bool:
    """Run a topic in a background thread. False if it is already running.

    A run can take minutes, longer than the web proxy waits for a response.
    """
    lock = _get_topic_lock(topic_id)
    if not lock.acquire(blocking=False):
        return False
    try:
        kwargs = dict(
            force=True,
            now=utcnow(),
            threads_client=get_threads_client(),
            deepseek_client=get_deepseek_client(),
        )

        def work() -> None:
            try:
                _run_safely(topic_id, **kwargs)
            finally:
                lock.release()

        threading.Thread(target=work, name=f"parse-topic-{topic_id}", daemon=True).start()
    except BaseException:
        lock.release()
        raise
    return True


def _run_safely(topic_id: int, **kwargs) -> dict:
    stats = _new_stats()
    try:
        _run_topic_locked(topic_id, stats=stats, **kwargs)
    except Exception as e:
        log.exception("parse topic %s crashed", topic_id)
        stats["errors"] += 1
        # Move next_run_at forward, otherwise the scheduler retries every minute.
        with SessionLocal() as db:
            topic = db.get(ParseTopic, topic_id)
            if topic is not None:
                _finish(topic, kwargs["now"], stats, "error", f"Внутренняя ошибка: {type(e).__name__}")
                db.commit()
    return stats


def _finish(
    topic: ParseTopic,
    now: datetime,
    stats: dict,
    status: str,
    error: str | None,
    min_delay: int = 5,
) -> None:
    topic.last_run_at = now
    topic.next_run_at = now + timedelta(minutes=max(min_delay, topic.interval_minutes))
    topic.last_status = status
    topic.last_error = error
    topic.last_run_stats_json = json.dumps(stats)


def _run_topic_locked(
    topic_id: int,
    *,
    force: bool,
    now: datetime,
    threads_client: ThreadsClient,
    deepseek_client: DeepSeekClient,
    stats: dict,
) -> None:
    settings = get_settings()

    with SessionLocal() as db:
        topic = db.get(ParseTopic, topic_id)
        if topic is None:
            return

        if not force:
            if not topic.is_active:
                return
            if is_in_quiet_hours(topic.quiet_start_hour, topic.quiet_end_hour, now, settings.TZ_DISPLAY):
                return

        acc: Account | None = topic.account
        queries = [str(q).strip() for q in _parse_json_list(topic.queries_json) if str(q).strip()]
        problem = None
        if acc is None or not acc.is_active:
            problem = "Привязанный аккаунт Threads отключён или не выбран"
        elif not queries:
            problem = "Не заданы поисковые запросы"
        if problem:
            _finish(topic, now, stats, "error", problem)
            db.commit()
            return

        # Stage 1 for every query first: new posts are stored right away, so neither the
        # AI limit nor a later failure can lose them.
        search_error, rate_limited = _collect(db, topic, acc, queries, threads_client, stats)
        ai_error = _classify_pending(db, topic, deepseek_client, stats)

        error = search_error or ai_error
        if rate_limited:
            _finish(topic, now, stats, "rate_limited", error, min_delay=60)
        elif error:
            status = "error" if search_error and not stats["fetched"] else "partial_error"
            _finish(topic, now, stats, status, error)
        else:
            _finish(topic, now, stats, "ok", None)
        db.commit()
        log.info("topic %s (%s) run finished: %s", topic.id, topic.name, stats)


def _collect(
    db: Session,
    topic: ParseTopic,
    acc: Account,
    queries: list[str],
    client: ThreadsClient,
    stats: dict,
) -> tuple[str | None, bool]:
    """Search every query, filter and store unseen posts. Returns (error, rate_limited)."""
    stop_words = [str(s).strip() for s in _parse_json_list(topic.stop_words_json) if str(s).strip()]
    token = decrypt_token(acc.access_token_enc)
    mine = ParsedPost.topic_id == topic.id
    seen_ids = set(db.scalars(select(ParsedPost.threads_post_id).where(mine)).all())
    hashes = set(db.scalars(select(ParsedPost.text_hash).where(mine)).all())
    run_error: str | None = None

    for query in queries:
        after: str | None = None
        for _page in range(max(1, get_settings().PARSER_MAX_PAGES)):
            try:
                res = client.keyword_search(
                    token=token,
                    query=query,
                    search_type=topic.search_type or "RECENT",
                    limit=25,
                    after=after,
                )
            except ThreadsRateLimitError as e:
                log.warning("topic %s rate limited: %s", topic.id, e.message)
                return f"Rate limit Threads API: {e.message}", True
            except ThreadsAPIError as e:
                run_error = f"Threads API ({query}): {e.message}"
                log.warning("topic %s search '%s' failed: %s", topic.id, query, e.message)
                if e.code == 190:
                    acc.last_error = e.message
                    db.commit()
                    return run_error, False
                break

            items = res.get("data") or []
            stats["fetched"] += len(items)
            seen_on_page = 0
            for item in items:
                post_id = str(item.get("id") or "").strip()
                if not post_id:
                    continue
                if post_id in seen_ids:
                    seen_on_page += 1
                    stats["skipped_seen"] += 1
                    continue
                parsed = _stage1(topic, item, post_id, query, stop_words, hashes)
                seen_ids.add(post_id)
                hashes.add(parsed.text_hash)
                stats["new"] += 1
                if parsed.status == "rejected_stage1":
                    stats["rejected_stage1"] += 1
                elif parsed.status == "accepted":
                    stats["accepted"] += 1
                db.add(parsed)
            db.commit()

            # Older pages matter only if this one had nothing we already knew.
            after = ((res.get("paging") or {}).get("cursors") or {}).get("after")
            if not items or seen_on_page or not after:
                break

    return run_error, False


def _stage1(
    topic: ParseTopic,
    item: dict,
    post_id: str,
    query: str,
    stop_words: list[str],
    hashes: set[str],
) -> ParsedPost:
    text = str(item.get("text") or "")
    is_reply = bool(item.get("is_reply", False))
    is_quote_post = bool(item.get("is_quote_post", False))
    author = item.get("username")
    permalink = item.get("permalink")
    media_type = item.get("media_type")

    s1 = evaluate_stage1(
        text=text,
        is_reply=is_reply,
        is_quote_post=is_quote_post,
        min_length=topic.min_length,
        allow_quote_posts=topic.allow_quote_posts,
        stop_words=stop_words,
        reference_text=topic.reference_text or "",
        embedding_threshold=topic.embedding_threshold,
        existing_hashes=hashes,
    )
    if not s1.passed:
        status = "rejected_stage1"
    else:
        status = "pending" if topic.ai_enabled else "accepted"

    return ParsedPost(
        topic_id=topic.id,
        threads_post_id=post_id,
        text_hash=s1.text_hash,
        author_username=str(author) if author else None,
        text=text,
        permalink=str(permalink) if permalink else None,
        media_type=str(media_type) if media_type else None,
        is_reply=is_reply,
        is_quote_post=is_quote_post,
        post_timestamp=_parse_threads_timestamp(item.get("timestamp")),
        matched_query=query[:255],
        embedding_score=s1.embedding_score,
        status=status,
        stage1_reason=None if s1.passed else (s1.reason or "")[:255],
    )


def _classify_pending(
    db: Session, topic: ParseTopic, client: DeepSeekClient, stats: dict
) -> str | None:
    """Stage 2 over stored posts: new ones, leftovers and earlier failures. Returns an error."""
    waiting = (ParsedPost.status == "pending") | (
        (ParsedPost.status == "error") & (ParsedPost.ai_attempts < MAX_AI_ATTEMPTS)
    )
    stmt = (
        select(ParsedPost)
        .where(ParsedPost.topic_id == topic.id, waiting)
        .order_by(ParsedPost.id)
    )

    if not topic.ai_enabled:
        for post in db.scalars(stmt).all():
            post.status = "accepted"
            post.ai_reasoning = None
            stats["accepted"] += 1
        db.commit()
        return None

    criteria: list[dict[str, str]] = []
    for c in _parse_json_list(topic.ai_criteria_json):
        if isinstance(c, dict):
            criteria.append({"name": str(c.get("name") or ""), "description": str(c.get("description") or "")})
        elif isinstance(c, str) and c.strip():
            criteria.append({"name": c.strip(), "description": ""})

    error: str | None = None
    for post in db.scalars(stmt.limit(max(0, get_settings().PARSER_MAX_AI_PER_RUN))).all():
        result = failure = None
        try:
            result = client.classify_post(
                post_text=post.text,
                author_username=post.author_username,
                topic_name=topic.name,
                topic_prompt=topic.ai_prompt or "",
                criteria=criteria,
            )
        except DeepSeekError as e:
            failure = e
            error = str(e)
            if e.service_wide:
                break  # posts stay pending until the API works again

        db.refresh(post)
        if post.status not in ("pending", "error"):
            continue  # deleted by the user while we were waiting
        if failure is not None:
            post.status = "error"
            post.ai_attempts += 1
            post.ai_reasoning = str(failure)
            stats["errors"] += 1
        else:
            post.ai_is_relevant = result.is_relevant
            post.ai_score = result.score
            post.ai_criteria_scores_json = json.dumps(result.criteria_scores, ensure_ascii=False)
            post.ai_intent = result.intent
            post.ai_reasoning = result.reasoning
            post.status = "accepted" if result.is_relevant else "rejected_ai"
            stats[post.status] += 1
        db.commit()

    stats["pending"] = db.scalar(
        select(func.count()).select_from(ParsedPost)
        .where(ParsedPost.topic_id == topic.id, ParsedPost.status == "pending")
    ) or 0
    return error


def parse_due_topics(
    now: datetime | None = None,
    threads_client: ThreadsClient | None = None,
    deepseek_client: DeepSeekClient | None = None,
) -> list[int]:
    """Scheduler tick: run all active topics that are due and outside quiet hours."""
    now = now or utcnow()
    settings = get_settings()
    ran: list[int] = []
    with SessionLocal() as db:
        topics = db.scalars(
            select(ParseTopic)
            .where(ParseTopic.is_active.is_(True))
            .order_by(ParseTopic.id)
        ).all()
        due_ids = [
            t.id
            for t in topics
            if (t.next_run_at is None or t.next_run_at <= now)
            and not is_in_quiet_hours(t.quiet_start_hour, t.quiet_end_hour, now, settings.TZ_DISPLAY)
        ]

    for tid in due_ids:
        try:
            run_topic(
                tid,
                force=False,
                now=now,
                threads_client=threads_client,
                deepseek_client=deepseek_client,
            )
            ran.append(tid)
        except Exception:
            log.exception("unexpected error running parse topic %s", tid)
    return ran
