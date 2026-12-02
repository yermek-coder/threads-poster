"""Reply chains: a root post plus continuations, each replying to the previous part."""

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import Post

REPLY_SCOPE = "threads_manage_replies"


def thread_parts(db: Session, post: Post) -> list[Post]:
    """All parts of the thread containing `post`, root first."""
    root_id = post.root_id or post.id
    return list(db.scalars(
        select(Post).where(or_(Post.id == root_id, Post.root_id == root_id))
        .order_by(Post.position, Post.id)
    ).all())


def previous_part(db: Session, post: Post) -> Post | None:
    """The part `post` replies to (None for a root). Deleted parts are skipped over."""
    if post.root_id is None:
        return None
    earlier = [p for p in thread_parts(db, post) if p.position < post.position]
    return earlier[-1] if earlier else None


def later_parts(db: Session, post: Post) -> list[Post]:
    return [p for p in thread_parts(db, post) if p.position > post.position]
