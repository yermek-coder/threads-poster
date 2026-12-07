from datetime import datetime, timezone
from typing import Annotated

from pydantic import BaseModel, PlainSerializer


def _iso_z(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


UTCDatetime = Annotated[datetime, PlainSerializer(_iso_z, return_type=str)]


class LoginIn(BaseModel):
    password: str


class AccountStats(BaseModel):
    scheduled: int = 0
    published: int = 0
    failed: int = 0


class AccountOut(BaseModel):
    id: int
    username: str
    name: str | None
    avatar_url: str | None
    token_expires_at: UTCDatetime | None
    is_active: bool
    last_error: str | None
    scopes: str | None = None
    stats: AccountStats


class LimitOut(BaseModel):
    quota_usage: int | None
    quota_total: int | None


class PostOut(BaseModel):
    id: int
    root_id: int | None
    position: int
    account_id: int | None
    account_username: str | None
    text: str
    scheduled_at: UTCDatetime
    status: str
    attempts: int
    last_error: str | None
    permalink: str | None
    published_at: UTCDatetime | None
    batch_id: str | None
    created_at: UTCDatetime
    # Continuations of a thread; only filled on root posts in lists and create responses.
    replies: list["PostOut"] = []

    @classmethod
    def from_model(cls, p, replies=()) -> "PostOut":
        return cls(
            id=p.id,
            root_id=p.root_id,
            position=p.position,
            replies=[cls.from_model(r) for r in replies],
            account_id=p.account_id,
            account_username=p.account.username if p.account else None,
            text=p.text,
            scheduled_at=p.scheduled_at,
            status=p.status,
            attempts=p.attempts,
            last_error=p.last_error,
            permalink=p.permalink,
            published_at=p.published_at,
            batch_id=p.batch_id,
            created_at=p.created_at,
        )


class PostList(BaseModel):
    items: list[PostOut]
    total: int


class PostPatch(BaseModel):
    text: str | None = None
    scheduled_at: datetime | None = None
    account_id: int | None = None


# --- Parser schemas ----------------------------------------------------------


class CriterionIn(BaseModel):
    name: str
    description: str = ""


class TopicIn(BaseModel):
    name: str
    account_id: int | None = None
    queries: list[str]
    search_type: str = "RECENT"
    is_active: bool = True
    interval_minutes: int = 60
    quiet_start_hour: int | None = None
    quiet_end_hour: int | None = None
    min_length: int = 20
    allow_quote_posts: bool = True
    stop_words: list[str] = []
    reference_text: str = ""
    embedding_threshold: float = 0.0
    ai_enabled: bool = True
    ai_prompt: str = ""
    ai_criteria: list[CriterionIn] = []


class TopicPatch(BaseModel):
    name: str | None = None
    account_id: int | None = None
    queries: list[str] | None = None
    search_type: str | None = None
    is_active: bool | None = None
    interval_minutes: int | None = None
    quiet_start_hour: int | None = None
    quiet_end_hour: int | None = None
    clear_quiet_hours: bool = False
    min_length: int | None = None
    allow_quote_posts: bool | None = None
    stop_words: list[str] | None = None
    reference_text: str | None = None
    embedding_threshold: float | None = None
    ai_enabled: bool | None = None
    ai_prompt: str | None = None
    ai_criteria: list[CriterionIn] | None = None


class TopicStats(BaseModel):
    pending: int = 0
    accepted: int = 0
    rejected_stage1: int = 0
    rejected_ai: int = 0
    error: int = 0


class TopicOut(BaseModel):
    id: int
    name: str
    account_id: int | None
    account_username: str | None
    queries: list[str]
    search_type: str
    is_active: bool
    interval_minutes: int
    quiet_start_hour: int | None
    quiet_end_hour: int | None
    min_length: int
    allow_quote_posts: bool
    stop_words: list[str]
    reference_text: str
    embedding_threshold: float
    ai_enabled: bool
    ai_prompt: str
    ai_criteria: list[CriterionIn]
    last_run_at: UTCDatetime | None
    next_run_at: UTCDatetime | None
    last_status: str | None
    last_error: str | None
    last_run_stats: dict | None
    stats: TopicStats
    is_running: bool = False
    created_at: UTCDatetime


class ParsedPostOut(BaseModel):
    id: int
    topic_id: int
    topic_name: str | None
    threads_post_id: str
    author_username: str | None
    text: str
    permalink: str | None
    media_type: str | None
    is_reply: bool
    is_quote_post: bool
    post_timestamp: UTCDatetime | None
    matched_query: str | None
    status: str
    stage1_reason: str | None
    embedding_score: float | None
    ai_is_relevant: bool | None
    ai_score: int | None
    ai_criteria_scores: dict[str, int] | None
    ai_intent: str | None
    ai_reasoning: str | None
    created_at: UTCDatetime


class ParsedPostList(BaseModel):
    items: list[ParsedPostOut]
    total: int
    intents: list[str]


class RunStartedOut(BaseModel):
    started: bool  # False: the topic was already running
    topic: TopicOut
