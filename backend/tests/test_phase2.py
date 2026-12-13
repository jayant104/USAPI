"""Phase 2 tests: FastHttpEngine, storage_state builder, and SemanticInspector."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import ensure_bootstrap_admin_key
from app.engines.browser_engine import build_storage_state
from app.engines.http_engine import HttpExecutionResult, classify_response
from app.engines.inspector_engine import extract_semantic_map
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_phase2.db"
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


def test_response_classification():
    assert classify_response(200, '{"ok":true}') == "ok"
    assert classify_response(403, "Please solve the CAPTCHA challenge") == "verification_required"
    assert classify_response(401, "Unauthorized") == "auth_expired"
    assert classify_response(429, "Too many requests") == "rate_limited"


def test_build_storage_state_from_bundle():
    state = build_storage_state(
        {
            "cookies": [{"name": "sid", "value": "123"}],
            "local_storage": {"theme": "dark"},
        },
        base_url="https://example.com",
    )
    assert state["cookies"][0]["domain"] == "example.com"
    assert state["origins"][0]["origin"] == "https://example.com"
    assert state["origins"][0]["localStorage"] == [{"name": "theme", "value": "dark"}]


@pytest.mark.asyncio
async def test_semantic_inspector_returns_map():
    mock_page = MagicMock()
    mock_page.evaluate = AsyncMock(
        return_value={
            "title": "Test",
            "url": "https://example.com",
            "element_count": 1,
            "elements": [{"id": "e1", "tag": "button", "role": "button", "name": "Submit"}],
        }
    )
    result = await extract_semantic_map(mock_page)
    assert result["element_count"] == 1
    assert result["elements"][0]["id"] == "e1"


@pytest.mark.asyncio
async def test_http_engine_route_with_encrypted_session(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    site_res = await ac.post(
        "/v1/websites",
        json={"name": "Example", "base_url": "https://example.com", "slug": "example"},
        headers=headers,
    )
    website_id = site_res.json()["id"]

    ses_res = await ac.post(
        "/v1/sessions/import",
        json={
            "website_id": website_id,
            "cookies": [{"name": "auth", "value": "tok_123"}],
        },
        headers=headers,
    )
    session_id = ses_res.json()["id"]

    mocked = HttpExecutionResult(
        status_code=200,
        headers={"content-type": "application/json"},
        body_text='{"user":"alice"}',
        json_data={"user": "alice"},
        latency_ms=42,
        classification="ok",
    )

    with patch("app.api.routes_engines.http_engine.execute", new=AsyncMock(return_value=mocked)):
        res = await ac.post(
            "/v1/engines/http/request",
            json={"session_id": session_id, "method": "GET", "url": "https://example.com/api/me"},
            headers=headers,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert body["latency_ms"] == 42
        assert body["data"] == {"user": "alice"}
