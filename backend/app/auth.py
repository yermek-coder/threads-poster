"""Session cookie, login rate limit and token encryption."""

import threading
import time
from collections import defaultdict, deque

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request
from itsdangerous import BadSignature, TimestampSigner

from .config import get_settings

SESSION_COOKIE = "session"
SESSION_MAX_AGE = 30 * 24 * 3600
OAUTH_STATE_COOKIE = "oauth_state"
OAUTH_STATE_MAX_AGE = 600


def _signer(salt: str) -> TimestampSigner:
    return TimestampSigner(get_settings().SECRET_KEY, salt=salt)


def make_session_token() -> str:
    return _signer("session").sign(b"ok").decode()


def session_valid(token: str | None) -> bool:
    if not token:
        return False
    try:
        return _signer("session").unsign(token, max_age=SESSION_MAX_AGE) == b"ok"
    except BadSignature:
        return False


def require_session(request: Request) -> None:
    if not session_valid(request.cookies.get(SESSION_COOKIE)):
        raise HTTPException(status_code=401, detail="Not authenticated")


def sign_state(state: str) -> str:
    return _signer("oauth_state").sign(state.encode()).decode()


def unsign_state(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _signer("oauth_state").unsign(value, max_age=OAUTH_STATE_MAX_AGE).decode()
    except BadSignature:
        return None


# --- token encryption -------------------------------------------------------

def encrypt_token(token: str) -> str:
    return Fernet(get_settings().fernet_key).encrypt(token.encode()).decode()


def decrypt_token(token_enc: str) -> str:
    return Fernet(get_settings().fernet_key).decrypt(token_enc.encode()).decode()


# --- login rate limit (in memory) ------------------------------------------

LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SEC = 600


class LoginRateLimiter:
    def __init__(self, max_attempts: int = LOGIN_MAX_ATTEMPTS, window: int = LOGIN_WINDOW_SEC):
        self.max_attempts = max_attempts
        self.window = window
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, ip: str) -> bool:
        """Registers an attempt; returns False if the IP is over the limit."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[ip]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.max_attempts:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


login_limiter = LoginRateLimiter()


def client_ip(request: Request) -> str:
    # Rightmost entry = the address the edge proxy (Caddy) actually saw; Next's rewrite
    # proxy passes X-Forwarded-For through unchanged. The leftmost entry is client-
    # controlled whenever a proxy appends instead of replacing, so it can't key a limiter.
    xff = request.headers.get("x-forwarded-for")
    if xff:
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"
