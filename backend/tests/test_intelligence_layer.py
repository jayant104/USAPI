"""Tests for USAPI Intelligence Layer: SiteSkill memory, Self-Healing Guard, and action=auto router."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.ratelimit import reset_rate_limits
from app.core.security import ensure_bootstrap_admin_key
from app.engines.guard import detect_interruption
from app.engines.http_engine import HttpExecutionResult
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_rate_limits()
    db_file = tmp_path / "test_intel.db"
    monkeypatch.setenv("USAPI_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")

    from app.core import config
    from app.db import session as db_session
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    config.get_settings.cache_clear()
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    db_session.engine = test_engine
    db_session.AsyncSessionLocal = async_sessionmaker(
        bind=test_engine, class_=AsyncSession, expire_on_commit=False
    )

    await db_session.init_db()
    async with db_session.AsyncSessionLocal() as db:
        admin_key = await ensure_bootstrap_admin_key(db)

    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac, admin_key

    await test_engine.dispose()


def test_guard_detects_captcha_and_waitlist():
    assert detect_interruption("Please verify you are human (g-recaptcha)") == "verification_required"
    assert detect_interruption("Checking your browser before accessing...") == "waiting"
    assert detect_interruption("Welcome to your dashboard", "Dashboard") is None


@pytest.mark.asyncio
async def test_skill_memory_and_auto_router(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    # Import site with a compiled operation
    imp = await ac.post(
        "/v1/discovery/import",
        json={
            "website": {"name": "Portal", "base_url": "https://portal.test"},
            "session": {"cookies": [{"name": "sid", "value": "v1"}]},
            "discovered_apis": [{"name": "get_orders", "method": "GET", "url": "https://portal.test/api/orders"}],
        },
        headers=headers,
    )
    assert imp.status_code == 201

    # Save a learned SiteSkill
    sk = await ac.post(
        "/v1/skills",
        json={
            "website": "portal-test",
            "goal": "upload photo and publish post",
            "url": "https://portal.test/posts",
            "steps": [{"type": "click", "target": "Image"}, {"type": "click", "target": "Post"}],
        },
        headers=headers,
    )
    assert sk.status_code == 201

    skills = await ac.get("/v1/skills?website=portal-test", headers=headers)
    assert len(skills.json()) == 1

    # action=auto routes to skill_cache when goal matches learned skill
    mock_inter = {
        "success": True,
        "status": "completed",
        "latency_ms": 120,
        "final_url": "https://portal.test/posts",
        "popups_dismissed": 1,
        "extracted": {"title": "Post created"},
    }
    with patch("app.api.routes_web.interact_steps", new=AsyncMock(return_value=mock_inter)):
        auto_skill = await ac.post(
            "/v1/web",
            json={"action": "auto", "website": "portal-test", "goal": "upload photo"},
            headers=headers,
        )
        assert auto_skill.status_code == 200
        body = auto_skill.json()
        assert body["success"] is True
        assert body["engine"] == "skill_cache"

    # action=auto routes to http_adapter when goal matches compiled XHR API
    mock_http = HttpExecutionResult(
        status_code=200,
        headers={},
        body_text='{"orders":[1,2]}',
        json_data={"orders": [1, 2]},
        latency_ms=18,
        classification="ok",
    )
    with patch("app.api.routes_web.run_adapter_operation", new=AsyncMock(return_value=mock_http)):
        auto_api = await ac.post(
            "/v1/web",
            json={"action": "auto", "website": "portal-test", "goal": "fetch orders list"},
            headers=headers,
        )
        assert auto_api.status_code == 200
        assert auto_api.json()["engine"] == "http_adapter"
        assert auto_api.json()["data"] == {"orders": [1, 2]}
