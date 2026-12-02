"""Minimal Threads Graph API client. Never logs tokens or the app secret."""

import logging
from typing import Any

import httpx

from .config import get_settings

GRAPH = "https://graph.threads.net"
API = f"{GRAPH}/v1.0"
AUTHORIZE_URL = "https://threads.net/oauth/authorize"

# httpx logs full request URLs (with access_token in the query) at INFO.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class ThreadsAPIError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.message = message
        self.code = code

    def __str__(self) -> str:
        return f"{self.message} (code {self.code})" if self.code is not None else self.message


class ThreadsClient:
    def __init__(self, timeout: float = 30.0):
        self.settings = get_settings()
        self.timeout = timeout

    def _request(self, method: str, url: str, *, params=None, data=None) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self.timeout) as c:
                resp = c.request(method, url, params=params, data=data)
        except httpx.HTTPError as e:
            # Don't include str(e): it may contain the URL with the token.
            raise ThreadsAPIError(f"Network error: {type(e).__name__}") from None
        try:
            body = resp.json()
        except ValueError:
            body = None
        if resp.status_code >= 400 or (isinstance(body, dict) and "error" in body):
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                code = err.get("code")
                raise ThreadsAPIError(
                    str(err.get("error_user_msg") or err.get("message") or "Unknown error"),
                    int(code) if isinstance(code, (int, str)) and str(code).isdigit() else None,
                )
            if isinstance(err, str):
                raise ThreadsAPIError(err)
            if isinstance(body, dict) and body.get("error_message"):
                # OAuth endpoints answer {"error_type", "code", "error_message"}.
                code = body.get("code")
                raise ThreadsAPIError(
                    str(body["error_message"]),
                    int(code) if isinstance(code, (int, str)) and str(code).isdigit() else None,
                )
            raise ThreadsAPIError(f"HTTP {resp.status_code}")
        if not isinstance(body, dict):
            raise ThreadsAPIError(f"Unexpected response (HTTP {resp.status_code})")
        return body

    # --- OAuth ---------------------------------------------------------------

    def exchange_code(self, code: str) -> str:
        body = self._request(
            "POST",
            f"{GRAPH}/oauth/access_token",
            data={
                "client_id": self.settings.THREADS_APP_ID,
                "client_secret": self.settings.THREADS_APP_SECRET,
                "grant_type": "authorization_code",
                "redirect_uri": self.settings.redirect_uri,
                "code": code,
            },
        )
        return body["access_token"]

    def exchange_long_lived(self, short_token: str) -> tuple[str, int]:
        body = self._request(
            "GET",
            f"{GRAPH}/access_token",
            params={
                "grant_type": "th_exchange_token",
                "client_secret": self.settings.THREADS_APP_SECRET,
                "access_token": short_token,
            },
        )
        return body["access_token"], int(body.get("expires_in") or 0)

    def refresh_token(self, token: str) -> tuple[str, int]:
        body = self._request(
            "GET",
            f"{GRAPH}/refresh_access_token",
            params={"grant_type": "th_refresh_token", "access_token": token},
        )
        return body["access_token"], int(body.get("expires_in") or 0)

    def get_me(self, token: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"{API}/me",
            params={
                "fields": "id,username,name,threads_profile_picture_url,threads_biography",
                "access_token": token,
            },
        )

    # --- publishing ----------------------------------------------------------

    def create_text_container(
        self, user_id: str, token: str, text: str, reply_to_id: str | None = None
    ) -> str:
        data = {"media_type": "TEXT", "text": text, "access_token": token}
        if reply_to_id:
            data["reply_to_id"] = reply_to_id
        body = self._request("POST", f"{API}/{user_id}/threads", data=data)
        return str(body["id"])

    def publish(self, user_id: str, token: str, creation_id: str) -> str:
        body = self._request(
            "POST",
            f"{API}/{user_id}/threads_publish",
            data={"creation_id": creation_id, "access_token": token},
        )
        return str(body["id"])

    def get_permalink(self, media_id: str, token: str) -> str | None:
        body = self._request(
            "GET", f"{API}/{media_id}", params={"fields": "permalink", "access_token": token}
        )
        return body.get("permalink")

    def publishing_limit(self, user_id: str, token: str) -> dict[str, int | None]:
        body = self._request(
            "GET",
            f"{API}/{user_id}/threads_publishing_limit",
            params={"fields": "quota_usage,config", "access_token": token},
        )
        item = (body.get("data") or [{}])[0]
        return {
            "quota_usage": item.get("quota_usage"),
            "quota_total": (item.get("config") or {}).get("quota_total"),
        }


def get_threads_client() -> ThreadsClient:
    return ThreadsClient()
