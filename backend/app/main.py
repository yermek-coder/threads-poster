import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import get_settings
from .db import init_db
from .routers import accounts, auth, parser, posts
from .scheduler import recover_on_startup, start_scheduler, stop_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("apscheduler").setLevel(logging.WARNING)  # no per-tick noise


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    recover_on_startup()
    if get_settings().SCHEDULER_ENABLED:
        start_scheduler()
    yield
    stop_scheduler()


app = FastAPI(title="Threads Poster", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)


@app.get("/api/health")
def health():
    return {"ok": True}


app.include_router(auth.router, prefix="/api")
app.include_router(accounts.router, prefix="/api")
app.include_router(posts.router, prefix="/api")
app.include_router(parser.router, prefix="/api")
