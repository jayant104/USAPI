"""Phase 5 tests: Verification Center job creation, one-time token, and auto-trigger."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import ensure_bootstrap_admin_key
from app.engines.http_engine import HttpExecutionResult
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_phase5.db"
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


@pytest.mark.asyncio
async def test_verification_trigger_and_restore_flow(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    # Import site + endpoint
    imp = await ac.post(
        "/v1/discovery/import",
        json={
            "website": {"name": "Portal", "base_url": "https://portal.test"},
            "session": {"cookies": [{"name": "sid", "value": "v1"}]},
            "discovered_apis": [{"method": "GET", "url": "https://portal.test/api/profile"}],
        },
        headers=headers,
    )
    assert imp.status_code == 201
    session_id = imp.json()["session_id"]

    # Simulate upstream returning CAPTCHA challenge -> triggers verification job
    challenged = HttpExecutionResult(
        status_code=403,
        headers={},
        body_text="Please solve CAPTCHA challenge",
        json_data=None,
        latency_ms=35,
        classification="verification_required",
    )
    with patch("app.adapters.executor.http_engine.execute", new=AsyncMock(return_value=challenged)):
        res = await ac.get("/v1/site/portal-test/get_api_profile", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is False
        assert body["status"] == "verification_required"
        ver_url = body["verification"]["verification_url"]
        assert ver_url.startswith("/verify/")

    # Built-in verify HTML page loads
    page_res = await ac.get(ver_url)
    assert page_res.status_code == 200
    assert "USAPI Live Verification" in page_res.text

    # Complete verification using one-time token
    token = ver_url.split("/verify/")[-1]
    comp = await ac.post(f"/v1/verifications/{token}/complete")
    assert comp.status_code == 200
    assert comp.json()["status"] == "session_restored"

    # Session is active again
    ses = await ac.get(f"/v1/sessions/{session_id}", headers=headers)
    assert ses.json()["status"] == "active"

    # Reusing same one-time token fails with 409
    again = await ac.post(f"/v1/verifications/{token}/complete")
    assert again.status_code == 409
