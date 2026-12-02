import uuid
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import case, delete, func, select, update
from sqlalchemy.orm import Session

from ..auth import require_session
from ..chains import REPLY_SCOPE, later_parts, previous_part, thread_parts
from ..db import as_utc, get_db, utcnow
from ..models import POST_STATUSES, Account, Post
from ..schemas import PostList, PostOut, PostPatch

router = APIRouter(prefix="/posts", dependencies=[Depends(require_session)])

TEXT_LIMIT = 500
PAST_TOLERANCE = timedelta(minutes=1)
MAX_BULK = 1000
MAX_REPLIES = 24
LOCKED = ("published", "publishing")
_dt = TypeAdapter(datetime)


def _check_text(text: Any) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return "Текст пустой"
    if len(text) > TEXT_LIMIT:
        return f"Текст длиннее {TEXT_LIMIT} символов ({len(text)})"
    return None


def _check_time(dt: datetime, now: datetime) -> str | None:
    if dt < now - PAST_TOLERANCE:
        return "Время публикации в прошлом"
    return None


def _coerce_id(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v)
    return None


def _check_account(db: Session, account_id: Any, cache: dict) -> str | None:
    account_id = _coerce_id(account_id)
    if account_id is None:
        return "Не указан аккаунт"
    if account_id not in cache:
        cache[account_id] = db.get(Account, account_id)
    acc = cache[account_id]
    if acc is None:
        return "Аккаунт не найден"
    if not acc.is_active:
        return "Аккаунт неактивен"
    return None


def _check_replies(db: Session, account_id: Any, replies: Any) -> list[str]:
    if not isinstance(replies, list):
        return ["Неверный формат частей цепочки"]
    if not replies:
        return []
    if len(replies) > MAX_REPLIES:
        return [f"В цепочке не больше {MAX_REPLIES + 1} частей"]
    msgs = [f"Часть {n}: {m}" for n, t in enumerate(replies, start=2) if (m := _check_text(t))]
    acc_id = _coerce_id(account_id)
    acc = db.get(Account, acc_id) if acc_id is not None else None
    if acc is not None and REPLY_SCOPE not in (acc.scopes or ""):
        msgs.append(f"Для цепочек переподключите аккаунт @{acc.username} (нужно право {REPLY_SCOPE})")
    return msgs


def _require_previous(db: Session, post: Post) -> None:
    """Reviving a continuation is pointless while the part before it will never go out."""
    prev = previous_part(db, post)
    if prev is not None and prev.status in ("failed", "canceled"):
        raise HTTPException(status_code=409, detail="Сначала повторите предыдущую часть цепочки")


def _requeue(post: Post, now: datetime) -> None:
    if post.status in ("failed", "canceled"):
        post.status = "scheduled"
        post.attempts = 0
        post.last_error = None
        post.container_id = None  # may have expired
    post.updated_at = now


def _get_post(db: Session, post_id: int) -> Post:
    post = db.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="Пост не найден")
    return post


@router.get("", response_model=PostList)
def list_posts(
    status: str | None = None,
    account_id: int | None = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    # The list is paged by thread (root posts); a thread matches if any of its parts does.
    filters = [Post.root_id.is_(None)]
    if status:
        statuses = [s for s in status.split(",") if s]
        if any(s not in POST_STATUSES for s in statuses):
            raise HTTPException(status_code=422, detail="Неизвестный статус")
        matching = select(func.coalesce(Post.root_id, Post.id)).where(Post.status.in_(statuses))
        filters.append(Post.id.in_(matching))
    if account_id is not None:
        filters.append(Post.account_id == account_id)
    total = db.scalar(select(func.count()).select_from(Post).where(*filters))
    is_sched = Post.status == "scheduled"
    rows = db.scalars(
        select(Post).where(*filters)
        .order_by(
            case((is_sched, 0), else_=1),            # scheduled first
            case((is_sched, Post.scheduled_at)).asc(),  # scheduled: soonest first
            Post.scheduled_at.desc(),                # others: newest first
            Post.id.desc(),
        )
        .limit(limit).offset(offset)
    ).all()
    replies: dict[int, list[Post]] = {}
    for p in db.scalars(
        select(Post).where(Post.root_id.in_([r.id for r in rows])).order_by(Post.position, Post.id)
    ):
        replies.setdefault(p.root_id, []).append(p)
    return PostList(items=[PostOut.from_model(p, replies.get(p.id, [])) for p in rows], total=total)


@router.post("/bulk", response_model=PostList)
def bulk_create(body: dict = Body(...), db: Session = Depends(get_db)):
    items = body.get("posts")
    if not isinstance(items, list) or not items:
        err = [{"index": -1, "error": "Список постов пуст"}]
        return JSONResponse(status_code=422, content={"detail": err, "errors": err})
    if len(items) > MAX_BULK:
        err = [{"index": -1, "error": f"Не больше {MAX_BULK} постов за раз"}]
        return JSONResponse(status_code=422, content={"detail": err, "errors": err})

    now = utcnow()
    cache: dict = {}
    errors: list[dict] = []
    parsed: list[tuple[int, list[str], datetime]] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append({"index": i, "error": "Неверный формат"})
            continue
        msgs = []
        if m := _check_account(db, item.get("account_id"), cache):
            msgs.append(m)
        if m := _check_text(item.get("text")):
            msgs.append(m)
        replies = item.get("replies") or []
        msgs.extend(_check_replies(db, item.get("account_id"), replies))
        when = None
        try:
            when = as_utc(_dt.validate_python(item.get("scheduled_at")))
        except ValidationError:
            msgs.append("Неверное время")
        if when is not None and (m := _check_time(when, now)):
            msgs.append(m)
        if msgs:
            errors.append({"index": i, "error": "; ".join(msgs)})
        else:
            parsed.append((_coerce_id(item["account_id"]), [item["text"], *replies], when))
    if errors:
        return JSONResponse(status_code=422, content={"detail": errors, "errors": errors})

    batch_id = uuid.uuid4().hex[:12]
    def make(account_id: int, text: str, when: datetime, **chain) -> Post:
        return Post(account_id=account_id, text=text, scheduled_at=when, status="scheduled",
                    attempts=0, batch_id=batch_id, created_at=now, updated_at=now, **chain)

    created: list[tuple[Post, list[Post]]] = []
    for account_id, texts, when in parsed:
        root = make(account_id, texts[0], when)
        db.add(root)
        db.flush()  # need root.id
        tail = [make(account_id, t, when, root_id=root.id, position=n)
                for n, t in enumerate(texts[1:], start=1)]
        db.add_all(tail)
        created.append((root, tail))
    db.commit()
    return PostList(items=[PostOut.from_model(r, t) for r, t in created], total=len(created))


@router.patch("/{post_id}", response_model=PostOut)
def patch_post(post_id: int, body: PostPatch, db: Session = Depends(get_db)):
    post = _get_post(db, post_id)
    if post.status not in ("scheduled", "failed", "canceled"):
        raise HTTPException(status_code=409, detail="Пост нельзя изменить в этом статусе")
    now = utcnow()
    fields = body.model_fields_set
    revived = post.status in ("failed", "canceled")
    if revived or "scheduled_at" in fields:
        _require_previous(db, post)
    if "text" in fields:
        if err := _check_text(body.text):
            raise HTTPException(status_code=422, detail=err)
        if body.text != post.text:
            post.text = body.text
            post.container_id = None  # stale container would publish the old text
    if "scheduled_at" in fields:
        if body.scheduled_at is None:
            raise HTTPException(status_code=422, detail="Неверное время")
        when = as_utc(body.scheduled_at)
        if err := _check_time(when, now):
            raise HTTPException(status_code=422, detail=err)
        post.scheduled_at = when
    if "account_id" in fields and body.account_id != post.account_id:
        parts = thread_parts(db, post)
        if post.root_id is not None or (len(parts) > 1 and any(p.status in LOCKED for p in parts)):
            raise HTTPException(status_code=409, detail="Аккаунт цепочки уже нельзя изменить")
        err = _check_account(db, body.account_id, {})
        if not err and len(parts) > 1:
            err = "; ".join(_check_replies(db, body.account_id, [p.text for p in parts[1:]]))
        if err:
            raise HTTPException(status_code=422, detail=err)
        for p in parts:
            p.account_id = body.account_id
            p.container_id = None
    _requeue(post, now)
    # Later parts follow a new time, and come back together with a revived part.
    if revived or "scheduled_at" in fields:
        for p in later_parts(db, post):
            if p.status not in LOCKED:
                p.scheduled_at = post.scheduled_at
                _requeue(p, now)
    db.commit()
    db.refresh(post)
    return PostOut.from_model(post)


@router.post("/{post_id}/cancel", response_model=PostOut)
def cancel_post(post_id: int, db: Session = Depends(get_db)):
    post = _get_post(db, post_id)
    later = [p.id for p in later_parts(db, post)]
    # Conditional UPDATE: the scheduler may have claimed the post (-> publishing) meanwhile.
    n = db.execute(
        update(Post)
        .where(Post.id == post_id, Post.status.in_(("scheduled", "failed")))
        .values(status="canceled", updated_at=utcnow())
    ).rowcount
    if n == 1 and later:  # nothing left for the later parts to reply to
        db.execute(
            update(Post)
            .where(Post.id.in_(later), Post.status.in_(("scheduled", "failed")))
            .values(status="canceled", updated_at=utcnow())
        )
    db.commit()
    if n != 1:
        raise HTTPException(status_code=409, detail="Пост нельзя отменить в этом статусе")
    db.refresh(post)
    return PostOut.from_model(post)


@router.post("/{post_id}/publish-now", response_model=PostOut)
def publish_now(post_id: int, db: Session = Depends(get_db)):
    post = _get_post(db, post_id)
    if post.status not in ("scheduled", "failed", "canceled"):
        raise HTTPException(status_code=409, detail="Пост нельзя опубликовать в этом статусе")
    if err := _check_account(db, post.account_id, {}):
        raise HTTPException(status_code=409, detail=err)
    _require_previous(db, post)
    now = utcnow()
    for p in [post, *later_parts(db, post)]:
        if p.status not in LOCKED:
            _requeue(p, now)
            p.scheduled_at = now
    db.commit()
    return PostOut.from_model(post)


@router.delete("/{post_id}")
def delete_post(post_id: int, db: Session = Depends(get_db)):
    post = _get_post(db, post_id)
    # Deleting a root removes the whole thread (cascade), so no part of it may be out.
    if post.root_id is None and any(p.status in LOCKED for p in thread_parts(db, post)):
        raise HTTPException(status_code=409, detail="Часть цепочки уже опубликована, удалить нельзя")
    n = db.execute(
        delete(Post).where(Post.id == post.id, Post.status.not_in(LOCKED))
    ).rowcount
    db.commit()
    if n != 1:
        raise HTTPException(status_code=409, detail="Опубликованный пост удалить нельзя")
    return {"ok": True}
