"""Phase 1 verification tests: Vault, API Keys, Websites, and Encrypted Sessions."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.security import ensure_bootstrap_admin_key
from app.core.vault import SessionVault
from app.db.models import EncryptedCredential
from app.db.session import AsyncSessionLocal, init_db
from app.main import create_app


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_usapi.db"
    monkeypatch.setenv("USAPI_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")

    # Reload cached settings and rebind engine for isolated test DB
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
        yield ac, admin_key, db_session.AsyncSessionLocal

    await test_engine.dispose()


def test_vault_encrypt_decrypt_and_aad():
    vault = SessionVault(key=os.urandom(32))
    secret = {"cookies": [{"name": "sid", "value": "secret123"}], "local_storage": {"token": "abc"}}
    nonce, ct = vault.encrypt_json(secret, aad="web_1:ses_1")
    assert b"secret123" not in ct
    assert vault.decrypt_json(nonce, ct, aad="web_1:ses_1") == secret

    with pytest.raises(InvalidTag):
        vault.decrypt_json(nonce, ct, aad="web_2:ses_1")


@pytest.mark.asyncio
async def test_health_and_auth_flow(client):
    ac, admin_key, _ = client

    res = await ac.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"

    # Unauthenticated request fails
    res = await ac.get("/v1/websites")
    assert res.status_code == 401

    # Create scoped key
    res = await ac.post(
        "/v1/keys",
        json={"name": "agent-1", "allowed_websites": ["demo-site"], "rate_limit_rpm": 60},
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert res.status_code == 201
    scoped_key = res.json()["raw_key"]
    assert scoped_key.startswith("usapi_live_")


@pytest.mark.asyncio
async def test_website_and_encrypted_session_lifecycle(client):
    ac, admin_key, session_maker = client
    headers = {"Authorization": f"Bearer {admin_key}"}

    # Register website
    res = await ac.post(
        "/v1/websites",
        json={"name": "Demo Site", "base_url": "https://example.com", "slug": "demo-site"},
        headers=headers,
    )
    assert res.status_code == 201
    website_id = res.json()["id"]

    # Import session with cookies + localStorage
    res = await ac.post(
        "/v1/sessions/import",
        json={
            "website_id": website_id,
            "label": "main-account",
            "cookies": [{"name": "session_id", "value": "super_secret_token"}],
            "local_storage": {"auth": "jwt_xyz"},
            "user_agent": "Mozilla/5.0",
        },
        headers=headers,
    )
    assert res.status_code == 201
    ses_data = res.json()
    session_id = ses_data["id"]
    assert ses_data["cookie_count"] == 1
    assert "super_secret_token" not in res.text

    # Verify ciphertext in DB does not contain plaintext secret and decrypts properly
    async with session_maker() as db:
        cred = (
            await db.execute(select(EncryptedCredential).where(EncryptedCredential.session_id == session_id))
        ).scalar_one()
        assert b"super_secret_token" not in cred.ciphertext
        vault = SessionVault()
        decrypted = vault.decrypt_json(cred.nonce, cred.ciphertext, aad=f"{website_id}:{session_id}")
        assert decrypted["cookies"][0]["value"] == "super_secret_token"
        assert decrypted["local_storage"]["auth"] == "jwt_xyz"

    # Revoke session
    res = await ac.delete(f"/v1/sessions/{session_id}", headers=headers)
    assert res.status_code == 200
    assert res.json()["status"] == "revoked"
