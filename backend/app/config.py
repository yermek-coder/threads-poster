import base64
import hashlib
from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_PASSWORD: str
    SECRET_KEY: str
    PUBLIC_BASE_URL: str = "http://localhost:3000"
    THREADS_APP_ID: str = ""
    THREADS_APP_SECRET: str = ""
    THREADS_SCOPES: str = "threads_basic,threads_content_publish,threads_manage_replies,threads_keyword_search"
    DATABASE_URL: str = "sqlite:///./data/app.db"
    TZ_DISPLAY: str = "Asia/Almaty"
    # Not in SPEC: lets tests run the app without the background scheduler.
    SCHEDULER_ENABLED: bool = True

    # Parser / DeepSeek / Embeddings
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"
    DEEPSEEK_MODEL: str = "deepseek-flash"
    EMBEDDING_PROVIDER: str = "auto"  # "auto" | "fastembed" | "tfidf"
    FASTEMBED_MODEL: str = "intfloat/multilingual-e5-small"
    PARSER_MAX_AI_PER_RUN: int = 30
    PARSER_MAX_PAGES: int = 3  # result pages per query while everything on them is new

    @field_validator("APP_PASSWORD", "SECRET_KEY")
    @classmethod
    def _not_blank(cls, v: str, info) -> str:
        # An empty APP_PASSWORD would accept `{"password": ""}`; an empty SECRET_KEY makes
        # session cookies forgeable. Refuse to start instead.
        if len(v.strip()) < (16 if info.field_name == "SECRET_KEY" else 1):
            raise ValueError(f"{info.field_name} is empty or too short")
        return v

    @property
    def public_base_url(self) -> str:
        return self.PUBLIC_BASE_URL.rstrip("/")

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_base_url}/api/auth/threads/callback"

    @property
    def cookie_secure(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def fernet_key(self) -> bytes:
        return base64.urlsafe_b64encode(hashlib.sha256(self.SECRET_KEY.encode()).digest())


@lru_cache
def get_settings() -> Settings:
    return Settings()
