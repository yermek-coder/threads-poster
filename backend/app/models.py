from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, UTCDateTime, utcnow

POST_STATUSES = ("scheduled", "publishing", "published", "failed", "canceled")
# "pending" waits for the AI stage; "deleted" is a tombstone so a removed post is not found again.
PARSED_POST_STATUSES = ("pending", "accepted", "rejected_stage1", "rejected_ai", "error", "deleted")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    threads_user_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(255), default="")
    name: Mapped[str | None] = mapped_column(String(255))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    access_token_enc: Mapped[str] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    token_refreshed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    scopes: Mapped[str | None] = mapped_column(String(512))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_error: Mapped[str | None] = mapped_column(Text)


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Nullable + SET NULL so history survives DELETE /accounts/{id}.
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # Reply chains: root has root_id NULL / position 0, continuations point at the root.
    root_id: Mapped[int | None] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), index=True, nullable=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    text: Mapped[str] = mapped_column(Text)
    scheduled_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    status: Mapped[str] = mapped_column(String(16), default="scheduled", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    container_id: Mapped[str | None] = mapped_column(String(64))
    threads_media_id: Mapped[str | None] = mapped_column(String(64))
    permalink: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    batch_id: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    account: Mapped[Account | None] = relationship(lazy="joined")


class ParseTopic(Base):
    __tablename__ = "parse_topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    queries_json: Mapped[str] = mapped_column(Text, default="[]")
    search_type: Mapped[str] = mapped_column(String(16), default="RECENT")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    quiet_start_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quiet_end_hour: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Stage 1 programmatic filtering
    min_length: Mapped[int] = mapped_column(Integer, default=20)
    allow_quote_posts: Mapped[bool] = mapped_column(Boolean, default=True)
    stop_words_json: Mapped[str] = mapped_column(Text, default="[]")
    reference_text: Mapped[str] = mapped_column(Text, default="")
    embedding_threshold: Mapped[float] = mapped_column(Float, default=0.0)

    # Stage 2 DeepSeek AI classification
    ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    ai_prompt: Mapped[str] = mapped_column(Text, default="")
    ai_criteria_json: Mapped[str] = mapped_column(Text, default="[]")

    # Execution state
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True, index=True)
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_stats_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    account: Mapped[Account | None] = relationship(lazy="joined")


class ParsedPost(Base):
    __tablename__ = "parsed_posts"
    __table_args__ = (
        UniqueConstraint("topic_id", "threads_post_id", name="uq_parsed_posts_topic_threads_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    topic_id: Mapped[int] = mapped_column(
        ForeignKey("parse_topics.id", ondelete="CASCADE"), index=True
    )
    threads_post_id: Mapped[str] = mapped_column(String(64), index=True)
    text_hash: Mapped[str] = mapped_column(String(64), index=True)
    author_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    permalink: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_reply: Mapped[bool] = mapped_column(Boolean, default=False)
    is_quote_post: Mapped[bool] = mapped_column(Boolean, default=False)
    post_timestamp: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    matched_query: Mapped[str | None] = mapped_column(String(255), nullable=True)

    status: Mapped[str] = mapped_column(String(32), default="accepted", index=True)
    stage1_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    embedding_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    ai_is_relevant: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ai_score: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ai_criteria_scores_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_intent: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    ai_reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_attempts: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)

    topic: Mapped[ParseTopic | None] = relationship(lazy="joined")
