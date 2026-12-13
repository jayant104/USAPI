"""Tests for Universal Web API (/v1/web), HTML extraction, clean upload link parsing, and MCP usapi_web."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.security import ensure_bootstrap_admin_key
from app.engines.http_engine import HttpExecutionResult
from app.engines.web_engine import _extract_clean_result_links, extract_from_html
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_web.db"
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


def test_extract_from_html_contacts_and_title():
    html = """
    <html><head><title>Acme Support</title><script>var x='ignore@js.com';</script></head>
    <body>
      <h1>Contact Us</h1>
      <p>Call +91 98765 43210 or email hello@acme.test</p>
      <a href="/pricing">Pricing</a>
    </body></html>
    """
    out = extract_from_html(html, "https://acme.test")
    assert out["title"] == "Acme Support"
    assert "hello@acme.test" in out["emails"]
    assert any("98765" in p for p in out["phones"])
    assert "https://acme.test/pricing" in out["links"]
    assert "ignore@js.com" not in out["text"]


def test_extract_clean_result_links_filters_noise():
    before = {"https://host.test/about", "https://host.test/logo.png"}
    after = [
        "https://host.test/about",
        "https://host.test/logo.png",
        "https://host.test/style.css",
        "https://host.test/f/abc123",
    ]
    links = _extract_clean_result_links(
        before_links=before,
        after_links=after,
        input_values=["https://host.test/f/abc123"],
        body_text="Share: https://host.test/f/abc123",
        origin_host="host.test",
    )
    assert links == ["https://host.test/f/abc123"]


@pytest.mark.asyncio
async def test_universal_web_extract_batch_and_mcp(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    mock_res = HttpExecutionResult(
        status_code=200,
        headers={"content-type": "text/html"},
        body_text="<html><title>Page One</title><body>Phone: +1 415 555 0199 Mail: info@one.test</body></html>",
        json_data=None,
        latency_ms=25,
        classification="ok",
    )
    with patch("app.api.routes_web.http_engine.execute", new=AsyncMock(return_value=mock_res)), patch(
        "app.engines.web_engine.http_engine.execute", new=AsyncMock(return_value=mock_res)
    ):
        ext = await ac.post(
            "/v1/web",
            json={"action": "extract", "url": "https://one.test"},
            headers=headers,
        )
        assert ext.status_code == 200
        assert ext.json()["data"]["title"] == "Page One"
        assert "info@one.test" in ext.json()["data"]["emails"]

        batch = await ac.post(
            "/v1/web",
            json={"action": "research_batch", "urls": ["https://one.test", "https://two.test"]},
            headers=headers,
        )
        assert batch.status_code == 200
        assert batch.json()["data"]["count"] == 2

        mcp_call = await ac.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "usapi_web", "arguments": {"action": "extract", "url": "https://one.test"}},
            },
            headers=headers,
        )
        assert mcp_call.status_code == 200
        assert mcp_call.json()["result"]["isError"] is False
