"""Encrypted session import, lifecycle metadata, and revocation endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import ApiKey, EncryptedCredential, SessionRecord, Website, utcnow
from app.db.session import get_db

router = APIRouter(prefix="/v1/sessions", tags=["sessions"])


class ImportSessionRequest(BaseModel):
    website_id: str
    label: str = Field(default="default", min_length=1, max_length=120)
    auth_method: str = Field(default="extension_import", max_length=40)
    user_agent: str | None = Field(default=None, max_length=500)
    cookies: list[dict[str, Any]] = Field(default_factory=list)
    local_storage: dict[str, str] = Field(default_factory=dict)
    session_storage: dict[str, str] = Field(default_factory=dict)
    storage_state: dict[str, Any] | None = None
    headers: dict[str, str] = Field(default_factory=dict)


class SessionResponse(BaseModel):
    id: str
    website_id: str
    label: str
    auth_method: str
    status: str
    user_agent: str | None
    cookie_count: int
    last_validated_at: datetime | None
    created_at: datetime


@router.post("/import", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def import_session(
    payload: ImportSessionRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> SessionResponse:
    result = await db.execute(select(Website).where(Website.id == payload.website_id))
    website = result.scalar_one_or_none()
    if not website:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Website not found.")
    check_website_permission(api_key, website.slug)

    cookies = payload.cookies
    if payload.storage_state and isinstance(payload.storage_state.get("cookies"), list):
        cookies = payload.storage_state["cookies"]

    session_record = SessionRecord(
        website_id=website.id,
        label=payload.label,
        auth_method=payload.auth_method,
        status="active",
        user_agent=payload.user_agent,
        cookie_count=len(cookies),
        last_validated_at=utcnow(),
    )
    db.add(session_record)
    await db.flush()

    secret_bundle = {
        "cookies": cookies,
        "local_storage": payload.local_storage,
        "session_storage": payload.session_storage,
        "storage_state": payload.storage_state,
        "headers": payload.headers,
        "user_agent": payload.user_agent,
    }
    vault = get_vault()
    nonce, ciphertext = vault.encrypt_json(secret_bundle, aad=f"{website.id}:{session_record.id}")

    cred = EncryptedCredential(
        session_id=session_record.id,
        nonce=nonce,
        ciphertext=ciphertext,
    )
    db.add(cred)
    await db.commit()
    await db.refresh(session_record)
    return SessionResponse.model_validate(session_record, from_attributes=True)


@router.get("", response_model=list[SessionResponse])
async def list_sessions(
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
    website_id: str | None = None,
) -> list[SessionResponse]:
    stmt = select(SessionRecord, Website.slug).join(Website, SessionRecord.website_id == Website.id)
    if website_id:
        stmt = stmt.where(SessionRecord.website_id == website_id)
    stmt = stmt.order_by(SessionRecord.created_at.desc())

    result = await db.execute(stmt)
    rows = result.all()

    allowed: set[str] | None = None
    if not api_key.is_admin and api_key.allowed_websites.strip() != "*":
        allowed = {w.strip() for w in api_key.allowed_websites.split(",") if w.strip()}

    items: list[SessionResponse] = []
    for session_record, slug in rows:
        if allowed is not None and slug not in allowed:
            continue
        items.append(SessionResponse.model_validate(session_record, from_attributes=True))
    return items


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> SessionResponse:
    result = await db.execute(
        select(SessionRecord, Website.slug)
        .join(Website, SessionRecord.website_id == Website.id)
        .where(SessionRecord.id == session_id)
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    session_record, slug = row
    check_website_permission(api_key, slug)
    return SessionResponse.model_validate(session_record, from_attributes=True)


@router.delete("/{session_id}")
async def revoke_session(
    session_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, str]:
    result = await db.execute(
        select(SessionRecord, Website.slug)
        .join(Website, SessionRecord.website_id == Website.id)
        .where(SessionRecord.id == session_id)
    )
    row = result.first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    session_record, slug = row
    check_website_permission(api_key, slug)
    await db.delete(session_record)
    await db.commit()
    return {"status": "revoked", "id": session_id}
