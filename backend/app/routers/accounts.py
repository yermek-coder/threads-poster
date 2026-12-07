from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..auth import decrypt_token, require_session
from ..db import get_db, utcnow
from ..models import Account, Post
from ..schemas import AccountOut, AccountStats, LimitOut
from ..threads_client import ThreadsAPIError, get_threads_client

router = APIRouter(prefix="/accounts", dependencies=[Depends(require_session)])


@router.get("", response_model=list[AccountOut])
def list_accounts(db: Session = Depends(get_db)):
    counts: dict[int, dict[str, int]] = {}
    rows = db.execute(
        select(Post.account_id, Post.status, func.count())
        .where(Post.status.in_(("scheduled", "published", "failed")))
        .group_by(Post.account_id, Post.status)
    ).all()
    for account_id, status, n in rows:
        counts.setdefault(account_id, {})[status] = n
    accounts = db.scalars(select(Account).order_by(Account.created_at, Account.id)).all()
    return [
        AccountOut(
            id=a.id, username=a.username, name=a.name, avatar_url=a.avatar_url,
            token_expires_at=a.token_expires_at, is_active=a.is_active, last_error=a.last_error,
            scopes=a.scopes,
            stats=AccountStats(**counts.get(a.id, {})),
        )
        for a in accounts
    ]


def _get_account(db: Session, account_id: int) -> Account:
    acc = db.get(Account, account_id)
    if acc is None:
        raise HTTPException(status_code=404, detail="Аккаунт не найден")
    return acc


@router.get("/{account_id}/limit", response_model=LimitOut)
def account_limit(account_id: int, db: Session = Depends(get_db)):
    acc = _get_account(db, account_id)
    try:
        return get_threads_client().publishing_limit(
            acc.threads_user_id, decrypt_token(acc.access_token_enc)
        )
    except ThreadsAPIError as e:
        raise HTTPException(status_code=502, detail=e.message)


@router.delete("/{account_id}")
def delete_account(account_id: int, db: Session = Depends(get_db)):
    acc = _get_account(db, account_id)
    db.execute(
        update(Post)
        .where(Post.account_id == acc.id, Post.status == "scheduled")
        .values(status="canceled", updated_at=utcnow())
    )
    db.delete(acc)  # remaining posts keep history with account_id = NULL
    db.commit()
    return {"ok": True}
