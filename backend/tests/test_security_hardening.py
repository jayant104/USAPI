"""Regression tests for SSRF protection, RFC 6265 cookie isolation, rate limiting, and verification hardening."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.core.ratelimit import reset_rate_limits
from app.core.security import ensure_bootstrap_admin_key
from app.core.ssrf import validate_outbound_url
from app.engines.http_engine import filter_cookies_for_url
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_rate_limits()
    db_file = tmp_path / "test_sec.db"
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


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1:8000/v1/local/bootstrap",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://[::1]/",
        "file:///etc/passwd",
        "http://user:pass@example.com/",
    ],
)
def test_ssrf_blocks_internal_and_disallowed_urls(blocked_url: str):
    with pytest.raises(HTTPException) as exc:
        validate_outbound_url(blocked_url, allow_localhost=False)
    assert exc.value.status_code == 400


def test_rfc6265_cookie_isolation():
    now = time.time()
    cookies = [
        {"name": "dom", "value": "1", "domain": ".example.com", "path": "/"},
        {"name": "sec", "value": "2", "domain": "example.com", "path": "/", "secure": True},
        {"name": "adm", "value": "3", "domain": "example.com", "path": "/admin"},
        {"name": "exp", "value": "4", "domain": "example.com", "path": "/", "expires": now - 60},
    ]

    # Other domain gets nothing
    assert filter_cookies_for_url(cookies, "https://attacker.com/") == {}

    # Plain HTTP does not get Secure cookie
    http_jar = filter_cookies_for_url(cookies, "http://api.example.com/public")
    assert http_jar == {"dom": "1"}

    # HTTPS /admin/users gets dom, sec, adm, but NOT expired exp
    admin_jar = filter_cookies_for_url(cookies, "https://example.com/admin/users")
    assert admin_jar == {"dom": "1", "sec": "2", "adm": "3"}


@pytest.mark.asyncio
async def test_api_ssrf_rate_limit_and_verification_hardening(client):
    ac, admin_key = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    # SSRF rejected at /v1/web
    ssrf_res = await ac.post(
        "/v1/web",
        json={"action": "extract", "url": "http://169.254.169.254/latest/meta-data/"},
        headers=headers,
    )
    assert ssrf_res.status_code == 400

    # Rate limit enforcement (rate_limit_rpm=2)
    key_res = await ac.post(
        "/v1/keys",
        json={"name": "limited-key", "allowed_websites": ["*"], "rate_limit_rpm": 2},
        headers=headers,
    )
    assert key_res.status_code == 201
    limited_headers = {"Authorization": f"Bearer {key_res.json()['raw_key']}"}

    assert (await ac.get("/v1/websites", headers=limited_headers)).status_code == 200
    assert (await ac.get("/v1/websites", headers=limited_headers)).status_code == 200
    r3 = await ac.get("/v1/websites", headers=limited_headers)
    assert r3.status_code == 429
    assert r3.headers.get("retry-after") == "60"

    # Malformed verification token rejected
    bad_ver = await ac.get("/verify/bad!token")
    assert bad_ver.status_code == 400

    # Proxied local/bootstrap blocked
    proxied = await ac.get("/v1/local/bootstrap", headers={"X-Forwarded-For": "1.2.3.4"})
    assert proxied.status_code == 403
