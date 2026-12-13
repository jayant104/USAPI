"""API Key generation, hashing, bootstrap, and FastAPI auth dependencies."""

from __future__ import annotations

from datetime import timedelta
import hashlib
import secrets
import sys
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DATA_DIR, get_settings
from app.core.ratelimit import check_rate_limit
from app.db.models import ApiKey, utcnow
from app.db.session import get_db

API_KEY_PREFIX = "usapi_live_"


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, sha256_hash)."""
    token = secrets.token_urlsafe(32)
    raw_key = f"{API_KEY_PREFIX}{token}"
    prefix = raw_key[:18]
    return raw_key, prefix, hash_api_key(raw_key)


async def ensure_bootstrap_admin_key(db: AsyncSession) -> str | None:
    """Create an initial admin API key if the api_keys table is empty."""
    count_result = await db.execute(select(func.count(ApiKey.id)))
    if (count_result.scalar() or 0) > 0:
        return None

    settings = get_settings()
    if settings.admin_key:
        raw_key = settings.admin_key.strip()
        prefix = raw_key[:18]
        key_hash = hash_api_key(raw_key)
    else:
        raw_key, prefix, key_hash = generate_api_key()
        if "pytest" not in sys.modules:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / ".admin.key").write_text(raw_key, encoding="utf-8")

    admin_record = ApiKey(
        name="bootstrap-admin",
        prefix=prefix,
        key_hash=key_hash,
        is_admin=True,
        allowed_websites="*",
        rate_limit_rpm=600,
        is_active=True,
    )
    db.add(admin_record)
    await db.commit()
    return raw_key


def _extract_bearer_token(authorization: str | None, x_api_key: str | None) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    if x_api_key:
        return x_api_key.strip()
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing API key. Provide 'Authorization: Bearer <key>' or 'X-API-Key'.",
    )


async def require_api_key(
    db: Annotated[AsyncSession, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
) -> ApiKey:
    """Validate API key and return the active ApiKey record."""
    raw_key = _extract_bearer_token(authorization, x_api_key)
    key_hash = hash_api_key(raw_key)

    result = await db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
    api_key = result.scalar_one_or_none()
    if not api_key or not api_key.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API key.",
        )

    check_rate_limit(api_key.id, api_key.rate_limit_rpm)

    now = utcnow()
    last_used = api_key.last_used_at
    if last_used is not None and last_used.tzinfo is None:
        now_cmp = now.replace(tzinfo=None)
    else:
        now_cmp = now
    if last_used is None or (now_cmp - last_used) > timedelta(seconds=60):
        api_key.last_used_at = now
        await db.commit()
    return api_key


async def require_admin_key(
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> ApiKey:
    """Ensure the authenticated API key has admin privileges."""
    if not api_key.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin API key required for this operation.",
        )
    return api_key


def check_website_permission(api_key: ApiKey, website_slug: str) -> None:
    """Raise 403 if the API key is not scoped for the requested website."""
    if api_key.is_admin or api_key.allowed_websites.strip() == "*":
        return
    allowed = {item.strip() for item in api_key.allowed_websites.split(",") if item.strip()}
    if website_slug not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API key does not have permission for website '{website_slug}'.",
        )
