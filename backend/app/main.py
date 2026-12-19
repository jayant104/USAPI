"""USAPI FastAPI entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes_discovery import router as discovery_router
from app.api.routes_engines import router as engines_router
from app.api.routes_health import router as health_router
from app.api.routes_keys import router as keys_router
from app.api.routes_mcp import router as mcp_router
from app.api.routes_sessions import router as sessions_router
from app.api.routes_verifications import router as verifications_router
from app.api.routes_web import router as web_router
from app.api.routes_websites import router as websites_router
from app.core.config import get_settings
from app.core.security import ensure_bootstrap_admin_key
from app.db.session import AsyncSessionLocal, init_db
from app.engines.browser_engine import browser_pool
from app.engines.http_engine import http_engine
from app.engines.testing_worker import testing_worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    async with AsyncSessionLocal() as db:
        await ensure_bootstrap_admin_key(db)
    await testing_worker.start()
    yield
    await testing_worker.stop()
    await http_engine.close()
    await browser_pool.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="USAPI — Universal Session-to-API Platform",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=r"^chrome-extension://.*$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(health_router)
    app.include_router(keys_router)
    app.include_router(websites_router)
    app.include_router(sessions_router)
    app.include_router(engines_router)
    app.include_router(discovery_router)
    app.include_router(mcp_router)
    app.include_router(verifications_router)
    app.include_router(web_router)
    return app


app = create_app()
