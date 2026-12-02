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
