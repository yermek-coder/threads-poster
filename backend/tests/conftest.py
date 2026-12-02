import os
import sys
import tempfile
from datetime import timedelta

import pytest

_tmp = tempfile.mkdtemp(prefix="threads-poster-test-")
os.environ.update(
    APP_PASSWORD="test-pass",
    SECRET_KEY="test-secret-key-0123456789",
    PUBLIC_BASE_URL="http://localhost:3000",
    DATABASE_URL=f"sqlite:///{_tmp}/test.db",
    SCHEDULER_ENABLED="false",
)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import encrypt_token, login_limiter  # noqa: E402
from app.db import Base, SessionLocal, engine, init_db, utcnow  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Account  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    init_db()
    yield
    Base.metadata.drop_all(engine)
    login_limiter.reset()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def authed(client):
    assert client.post("/api/login", json={"password": "test-pass"}).status_code == 200
    return client


@pytest.fixture
def account():
    with SessionLocal() as db:
        acc = Account(
            threads_user_id="111", username="alice", access_token_enc=encrypt_token("tok"),
            scopes="threads_basic,threads_content_publish,threads_manage_replies",
            token_expires_at=utcnow() + timedelta(days=50), is_active=True,
        )
        db.add(acc)
        db.commit()
        return acc
