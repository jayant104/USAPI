"""API Key management endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import generate_api_key, require_admin_key
from app.db.models import ApiKey
from app.db.session import get_db

router = APIRouter(prefix="/v1/keys", tags=["api-keys"])


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    allowed_websites: list[str] = Field(default_factory=lambda: ["*"])
    rate_limit_rpm: int = Field(default=120, ge=1, le=10000)
    is_admin: bool = False


class ApiKeyResponse(BaseModel):
    id: str
    name: str
    prefix: str
    is_admin: bool
    allowed_websites: list[str]
    rate_limit_rpm: int
    is_active: bool
    created_at: datetime


class CreateApiKeyResponse(ApiKeyResponse):
    raw_key: str


def _to_response(key: ApiKey) -> ApiKeyResponse:
    allowed = [w.strip() for w in key.allowed_websites.split(",") if w.strip()]
    return ApiKeyResponse(
        id=key.id,
        name=key.name,
        prefix=key.prefix,
        is_admin=key.is_admin,
        allowed_websites=allowed,
        rate_limit_rpm=key.rate_limit_rpm,
        is_active=key.is_active,
        created_at=key.created_at,
    )


@router.post("", response_model=CreateApiKeyResponse, status_code=status.HTTP_201_CREATED)
async def create_key(
    payload: CreateApiKeyRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_admin_key)],
) -> CreateApiKeyResponse:
    raw_key, prefix, key_hash = generate_api_key()
    allowed_str = ",".join(payload.allowed_websites) if payload.allowed_websites else "*"
    record = ApiKey(
        name=payload.name,
        prefix=prefix,
        key_hash=key_hash,
        is_admin=payload.is_admin,
        allowed_websites=allowed_str,
        rate_limit_rpm=payload.rate_limit_rpm,
        is_active=True,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    base = _to_response(record)
    return CreateApiKeyResponse(**base.model_dump(), raw_key=raw_key)


@router.get("", response_model=list[ApiKeyResponse])
async def list_keys(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_admin_key)],
) -> list[ApiKeyResponse]:
    result = await db.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
    return [_to_response(k) for k in result.scalars().all()]


@router.delete("/{key_id}")
async def revoke_key(
    key_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    admin_key: Annotated[ApiKey, Depends(require_admin_key)],
) -> dict[str, str]:
    if key_id == admin_key.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot revoke the currently authenticating admin key.",
        )
    result = await db.execute(select(ApiKey).where(ApiKey.id == key_id))
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found.")
    record.is_active = False
    await db.commit()
    return {"status": "revoked", "id": key_id}
