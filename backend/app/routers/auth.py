import hmac
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import (
    OAUTH_STATE_COOKIE, OAUTH_STATE_MAX_AGE, SESSION_COOKIE, SESSION_MAX_AGE,
    client_ip, encrypt_token, login_limiter, make_session_token, require_session,
    session_valid, sign_state, unsign_state,
)
from ..config import get_settings
from ..db import get_db, utcnow
from ..models import Account
from ..schemas import LoginIn
from ..threads_client import AUTHORIZE_URL, ThreadsAPIError, get_threads_client

log = logging.getLogger("auth")
router = APIRouter()

OAUTH_COOKIE_PATH = "/api/auth/threads"


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    if not login_limiter.hit(client_ip(request)):
        raise HTTPException(status_code=429, detail="Слишком много попыток, попробуйте позже")
    settings = get_settings()
    if not hmac.compare_digest(body.password.encode(), settings.APP_PASSWORD.encode()):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    response.set_cookie(
        SESSION_COOKIE, make_session_token(), max_age=SESSION_MAX_AGE, httponly=True,
        secure=settings.cookie_secure, samesite="lax", path="/",
    )
    return {"ok": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    return {"authenticated": session_valid(request.cookies.get(SESSION_COOKIE))}


@router.get("/auth/threads/start", dependencies=[Depends(require_session)])
def threads_start():
    settings = get_settings()
    state = secrets.token_urlsafe(24)
    query = urlencode({
        "client_id": settings.THREADS_APP_ID,
        "redirect_uri": settings.redirect_uri,
        "scope": settings.THREADS_SCOPES,
        "response_type": "code",
        "state": state,
    })
    resp = RedirectResponse(f"{AUTHORIZE_URL}?{query}", status_code=302)
    resp.set_cookie(
        OAUTH_STATE_COOKIE, sign_state(state), max_age=OAUTH_STATE_MAX_AGE, httponly=True,
        secure=settings.cookie_secure, samesite="lax", path=OAUTH_COOKIE_PATH,
    )
    return resp


def _accounts_redirect(**params: str) -> RedirectResponse:
    resp = RedirectResponse(f"/accounts?{urlencode(params)}", status_code=302)
    resp.delete_cookie(OAUTH_STATE_COOKIE, path=OAUTH_COOKIE_PATH)
    return resp


@router.get("/auth/threads/callback")
def threads_callback(request: Request, db: Session = Depends(get_db)):
    if not session_valid(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse("/login", status_code=302)
    q = request.query_params
    if q.get("error"):
        return _accounts_redirect(error=q.get("error_description") or q.get("error"))
    expected = unsign_state(request.cookies.get(OAUTH_STATE_COOKIE))
    state = q.get("state") or ""
    if not expected or not hmac.compare_digest(expected, state):
        return _accounts_redirect(error="Неверный или просроченный state, попробуйте снова")
    code = (q.get("code") or "").split("#")[0]
    if not code:
        return _accounts_redirect(error="Нет code в ответе Threads")

    client = get_threads_client()
    try:
        short = client.exchange_code(code)
        token, expires_in = client.exchange_long_lived(short)
        me = client.get_me(token)
    except (ThreadsAPIError, KeyError) as e:
        msg = e.message if isinstance(e, ThreadsAPIError) else "Неожиданный ответ Threads"
        log.warning("oauth callback failed: %s", msg)
        return _accounts_redirect(error=msg)

    now = utcnow()
    uid = str(me["id"])
    acc = db.scalar(select(Account).where(Account.threads_user_id == uid))
    if acc is None:
        acc = Account(threads_user_id=uid, created_at=now)
        db.add(acc)
    acc.username = me.get("username") or uid
    acc.name = me.get("name")
    acc.avatar_url = me.get("threads_profile_picture_url")
    acc.access_token_enc = encrypt_token(token)
    acc.token_expires_at = now + timedelta(seconds=expires_in or 60 * 24 * 3600)
    acc.token_refreshed_at = now
    acc.scopes = get_settings().THREADS_SCOPES
    acc.is_active = True
    acc.last_error = None
    db.commit()
    log.info("account connected: @%s", acc.username)
    return _accounts_redirect(connected=acc.username)


@router.post("/meta/uninstall")
async def meta_uninstall(request: Request):
    log.info("meta uninstall callback received (%s bytes)", len(await request.body()))
    return {"ok": True}


@router.post("/meta/delete")
async def meta_delete(request: Request):
    log.info("meta data-deletion callback received (%s bytes)", len(await request.body()))
    return {"ok": True}
