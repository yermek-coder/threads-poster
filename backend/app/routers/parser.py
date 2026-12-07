import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..auth import require_session
from ..db import get_db, utcnow
from ..models import Account, ParsedPost, ParseTopic
from ..parser_nlp import invalid_regex_entry
from ..parser_service import is_running, start_topic_run
from ..schemas import (
    CriterionIn,
    ParsedPostList,
    ParsedPostOut,
    RunStartedOut,
    TopicIn,
    TopicOut,
    TopicPatch,
    TopicStats,
)

router = APIRouter(prefix="/parser", dependencies=[Depends(require_session)])


def _json_loads_safe(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _topic_out(t: ParseTopic, stats: TopicStats | None = None) -> TopicOut:
    raw_criteria = _json_loads_safe(t.ai_criteria_json, [])
    criteria = []
    if isinstance(raw_criteria, list):
        for c in raw_criteria:
            if isinstance(c, dict):
                criteria.append(
                    CriterionIn(name=str(c.get("name") or ""), description=str(c.get("description") or ""))
                )
            elif isinstance(c, str) and c.strip():
                criteria.append(CriterionIn(name=c.strip(), description=""))

    return TopicOut(
        id=t.id,
        name=t.name,
        account_id=t.account_id,
        account_username=t.account.username if t.account else None,
        queries=[str(x) for x in (_json_loads_safe(t.queries_json, []) or [])],
        search_type=t.search_type,
        is_active=t.is_active,
        interval_minutes=t.interval_minutes,
        quiet_start_hour=t.quiet_start_hour,
        quiet_end_hour=t.quiet_end_hour,
        min_length=t.min_length,
        allow_quote_posts=t.allow_quote_posts,
        stop_words=[str(x) for x in (_json_loads_safe(t.stop_words_json, []) or [])],
        reference_text=t.reference_text or "",
        embedding_threshold=t.embedding_threshold,
        ai_enabled=t.ai_enabled,
        ai_prompt=t.ai_prompt or "",
        ai_criteria=criteria,
        last_run_at=t.last_run_at,
        next_run_at=t.next_run_at,
        last_status=t.last_status,
        last_error=t.last_error,
        last_run_stats=_json_loads_safe(t.last_run_stats_json, None),
        stats=stats or TopicStats(),
        is_running=is_running(t.id),
        created_at=t.created_at,
    )


def _topic_stats_map(db: Session) -> dict[int, TopicStats]:
    rows = db.execute(
        select(ParsedPost.topic_id, ParsedPost.status, func.count())
        .where(ParsedPost.status != "deleted")
        .group_by(ParsedPost.topic_id, ParsedPost.status)
    ).all()
    raw: dict[int, dict[str, int]] = {}
    for tid, st, cnt in rows:
        raw.setdefault(tid, {})[st] = cnt
    return {tid: TopicStats(**vals) for tid, vals in raw.items()}


def _validate_topic_fields(
    *,
    name: str,
    queries: list[str],
    search_type: str,
    interval_minutes: int,
    quiet_start_hour: int | None,
    quiet_end_hour: int | None,
    min_length: int,
    embedding_threshold: float,
    account_id: int | None,
    db: Session,
) -> list[str]:
    if not name.strip():
        raise HTTPException(status_code=422, detail="Название темы не может быть пустым")
    clean_queries = [q.strip() for q in queries if q and q.strip()]
    if not clean_queries:
        raise HTTPException(status_code=422, detail="Укажите хотя бы один поисковый запрос")
    if search_type.upper() not in ("RECENT", "TOP"):
        raise HTTPException(status_code=422, detail="search_type должен быть RECENT или TOP")
    if interval_minutes < 5 or interval_minutes > 10080:
        raise HTTPException(status_code=422, detail="Интервал должен быть от 5 до 10080 минут")
    if (quiet_start_hour is None) != (quiet_end_hour is None):
        raise HTTPException(status_code=422, detail="Укажите оба часа окна тишины или оставьте оба пустыми")
    if quiet_start_hour is not None and not (0 <= quiet_start_hour <= 23 and 0 <= quiet_end_hour <= 23):
        raise HTTPException(status_code=422, detail="Часы окна тишины должны быть от 0 до 23")
    if min_length < 0 or min_length > 5000:
        raise HTTPException(status_code=422, detail="Минимальная длина должна быть от 0 до 5000")
    if not (0.0 <= embedding_threshold <= 1.0):
        raise HTTPException(status_code=422, detail="Порог эмбеддингов должен быть от 0.0 до 1.0")
    if account_id is not None and db.get(Account, account_id) is None:
        raise HTTPException(status_code=422, detail="Выбранный аккаунт не найден")
    return clean_queries


def _validate_stop_words(stop_words: list[str]) -> None:
    bad = invalid_regex_entry(stop_words)
    if bad is not None:
        raise HTTPException(status_code=422, detail=f"Неверное регулярное выражение: {bad}")


@router.get("/topics", response_model=list[TopicOut])
def list_topics(db: Session = Depends(get_db)):
    stats_map = _topic_stats_map(db)
    topics = db.scalars(select(ParseTopic).order_by(ParseTopic.created_at.desc(), ParseTopic.id.desc())).all()
    return [_topic_out(t, stats_map.get(t.id)) for t in topics]


@router.post("/topics", response_model=TopicOut, status_code=201)
def create_topic(body: TopicIn, db: Session = Depends(get_db)):
    clean_queries = _validate_topic_fields(
        name=body.name,
        queries=body.queries,
        search_type=body.search_type,
        interval_minutes=body.interval_minutes,
        quiet_start_hour=body.quiet_start_hour,
        quiet_end_hour=body.quiet_end_hour,
        min_length=body.min_length,
        embedding_threshold=body.embedding_threshold,
        account_id=body.account_id,
        db=db,
    )
    _validate_stop_words(body.stop_words)
    now = utcnow()
    topic = ParseTopic(
        name=body.name.strip(),
        account_id=body.account_id,
        queries_json=json.dumps(clean_queries, ensure_ascii=False),
        search_type=body.search_type.upper(),
        is_active=body.is_active,
        interval_minutes=body.interval_minutes,
        quiet_start_hour=body.quiet_start_hour,
        quiet_end_hour=body.quiet_end_hour,
        min_length=body.min_length,
        allow_quote_posts=body.allow_quote_posts,
        stop_words_json=json.dumps([s.strip() for s in body.stop_words if s.strip()], ensure_ascii=False),
        reference_text=body.reference_text.strip(),
        embedding_threshold=body.embedding_threshold,
        ai_enabled=body.ai_enabled,
        ai_prompt=body.ai_prompt.strip(),
        ai_criteria_json=json.dumps(
            [{"name": c.name.strip(), "description": c.description.strip()} for c in body.ai_criteria if c.name.strip()],
            ensure_ascii=False,
        ),
        next_run_at=now if body.is_active else None,
        created_at=now,
        updated_at=now,
    )
    db.add(topic)
    db.commit()
    db.refresh(topic)
    return _topic_out(topic)


@router.patch("/topics/{topic_id}", response_model=TopicOut)
def update_topic(topic_id: int, body: TopicPatch, db: Session = Depends(get_db)):
    topic = db.get(ParseTopic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="Тема не найдена")

    fields_set = body.model_fields_set
    new_name = body.name if "name" in fields_set and body.name is not None else topic.name
    new_queries = body.queries if "queries" in fields_set and body.queries is not None else _json_loads_safe(topic.queries_json, [])
    new_search_type = body.search_type if "search_type" in fields_set and body.search_type is not None else topic.search_type
    new_interval = body.interval_minutes if "interval_minutes" in fields_set and body.interval_minutes is not None else topic.interval_minutes
    new_q_start = None if body.clear_quiet_hours else (body.quiet_start_hour if "quiet_start_hour" in fields_set else topic.quiet_start_hour)
    new_q_end = None if body.clear_quiet_hours else (body.quiet_end_hour if "quiet_end_hour" in fields_set else topic.quiet_end_hour)
    new_min_len = body.min_length if "min_length" in fields_set and body.min_length is not None else topic.min_length
    new_emb_thresh = body.embedding_threshold if "embedding_threshold" in fields_set and body.embedding_threshold is not None else topic.embedding_threshold
    new_account_id = body.account_id if "account_id" in fields_set else topic.account_id

    clean_queries = _validate_topic_fields(
        name=new_name,
        queries=new_queries,
        search_type=new_search_type,
        interval_minutes=new_interval,
        quiet_start_hour=new_q_start,
        quiet_end_hour=new_q_end,
        min_length=new_min_len,
        embedding_threshold=new_emb_thresh,
        account_id=new_account_id,
        db=db,
    )

    if body.stop_words is not None:
        _validate_stop_words(body.stop_words)

    topic.name = new_name.strip()
    topic.account_id = new_account_id
    topic.queries_json = json.dumps(clean_queries, ensure_ascii=False)
    topic.search_type = new_search_type.upper()
    topic.interval_minutes = new_interval
    topic.quiet_start_hour = new_q_start
    topic.quiet_end_hour = new_q_end
    topic.min_length = new_min_len
    topic.embedding_threshold = new_emb_thresh

    if "is_active" in fields_set and body.is_active is not None:
        topic.is_active = body.is_active
        if body.is_active and topic.next_run_at is None:
            topic.next_run_at = utcnow()
    if "allow_quote_posts" in fields_set and body.allow_quote_posts is not None:
        topic.allow_quote_posts = body.allow_quote_posts
    if "stop_words" in fields_set and body.stop_words is not None:
        topic.stop_words_json = json.dumps(
            [s.strip() for s in body.stop_words if s.strip()], ensure_ascii=False
        )
    if "reference_text" in fields_set and body.reference_text is not None:
        topic.reference_text = body.reference_text.strip()
    if "ai_enabled" in fields_set and body.ai_enabled is not None:
        topic.ai_enabled = body.ai_enabled
    if "ai_prompt" in fields_set and body.ai_prompt is not None:
        topic.ai_prompt = body.ai_prompt.strip()
    if "ai_criteria" in fields_set and body.ai_criteria is not None:
        topic.ai_criteria_json = json.dumps(
            [{"name": c.name.strip(), "description": c.description.strip()} for c in body.ai_criteria if c.name.strip()],
            ensure_ascii=False,
        )

    topic.updated_at = utcnow()
    db.commit()
    db.refresh(topic)
    stats_map = _topic_stats_map(db)
    return _topic_out(topic, stats_map.get(topic.id))


@router.delete("/topics/{topic_id}")
def delete_topic(topic_id: int, db: Session = Depends(get_db)):
    topic = db.get(ParseTopic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="Тема не найдена")
    db.delete(topic)
    db.commit()
    return {"ok": True}


@router.post("/topics/{topic_id}/run", response_model=RunStartedOut, status_code=202)
def run_topic_now(topic_id: int, db: Session = Depends(get_db)):
    topic = db.get(ParseTopic, topic_id)
    if topic is None:
        raise HTTPException(status_code=404, detail="Тема не найдена")
    out = _topic_out(topic, _topic_stats_map(db).get(topic.id))
    started = start_topic_run(topic_id)
    out.is_running = True
    return RunStartedOut(started=started, topic=out)


def _tombstone(*where):
    """Blank the post but keep its id and hash, so the next run does not bring it back."""
    return (
        update(ParsedPost)
        .where(ParsedPost.status != "deleted", *where)
        .values(
            status="deleted", text="", author_username=None, permalink=None,
            ai_reasoning=None, ai_criteria_scores_json=None, ai_intent=None, ai_score=None,
        )
    )


@router.post("/topics/{topic_id}/clear")
def clear_topic_posts(
    topic_id: int,
    status: str | None = Query(None),
    db: Session = Depends(get_db),
):
    if db.get(ParseTopic, topic_id) is None:
        raise HTTPException(status_code=404, detail="Тема не найдена")
    where = [ParsedPost.topic_id == topic_id]
    if status and status != "all":
        where.append(ParsedPost.status == status)
    res = db.execute(_tombstone(*where))
    db.commit()
    return {"deleted": res.rowcount}


@router.get("/posts", response_model=ParsedPostList)
def list_parsed_posts(
    topic_id: int | None = Query(None),
    status: str | None = Query(None),
    min_score: int | None = Query(None, ge=0, le=100),
    intent: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    stmt = select(ParsedPost)
    count_stmt = select(func.count()).select_from(ParsedPost)

    filters = [ParsedPost.status != "deleted"]
    if topic_id is not None:
        filters.append(ParsedPost.topic_id == topic_id)
    if status and status != "all":
        filters.append(ParsedPost.status == status)
    if min_score is not None:
        filters.append(ParsedPost.ai_score >= min_score)
    if intent and intent.strip():
        filters.append(ParsedPost.ai_intent == intent.strip())
    if q and q.strip():
        needle = q.strip().casefold()
        filters.append(
            func.casefold(ParsedPost.text).contains(needle, autoescape=True)
            | func.casefold(ParsedPost.author_username).contains(needle, autoescape=True)
        )

    for f in filters:
        stmt = stmt.where(f)
        count_stmt = count_stmt.where(f)

    total = db.scalar(count_stmt) or 0
    rows = db.scalars(
        stmt.order_by(ParsedPost.created_at.desc(), ParsedPost.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    intent_stmt = select(ParsedPost.ai_intent).where(
        ParsedPost.ai_intent.is_not(None), ParsedPost.ai_intent != ""
    )
    if topic_id is not None:
        intent_stmt = intent_stmt.where(ParsedPost.topic_id == topic_id)
    intents = sorted({i for i in db.scalars(intent_stmt.distinct()).all() if i})

    items = [
        ParsedPostOut(
            id=p.id,
            topic_id=p.topic_id,
            topic_name=p.topic.name if p.topic else None,
            threads_post_id=p.threads_post_id,
            author_username=p.author_username,
            text=p.text,
            permalink=p.permalink,
            media_type=p.media_type,
            is_reply=p.is_reply,
            is_quote_post=p.is_quote_post,
            post_timestamp=p.post_timestamp,
            matched_query=p.matched_query,
            status=p.status,
            stage1_reason=p.stage1_reason,
            embedding_score=p.embedding_score,
            ai_is_relevant=p.ai_is_relevant,
            ai_score=p.ai_score,
            ai_criteria_scores=_json_loads_safe(p.ai_criteria_scores_json, None),
            ai_intent=p.ai_intent,
            ai_reasoning=p.ai_reasoning,
            created_at=p.created_at,
        )
        for p in rows
    ]
    return ParsedPostList(items=items, total=total, intents=intents)


@router.delete("/posts/{post_id}")
def delete_parsed_post(post_id: int, db: Session = Depends(get_db)):
    res = db.execute(_tombstone(ParsedPost.id == post_id))
    db.commit()
    if not res.rowcount:
        raise HTTPException(status_code=404, detail="Пост не найден")
    return {"ok": True}
