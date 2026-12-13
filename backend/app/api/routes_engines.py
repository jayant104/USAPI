"""Engine execution endpoints: Tier 1 Fast HTTP & Tier 2 Semantic Browser Inspection."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import ApiKey, EncryptedCredential, RequestLog, SessionRecord, Website
from app.db.session import get_db
from app.engines.browser_engine import browser_pool
from app.engines.http_engine import http_engine
from app.engines.inspector_engine import extract_semantic_map

router = APIRouter(prefix="/v1/engines", tags=["engines"])


class HttpEngineRequest(BaseModel):
    session_id: str
    method: str = Field(default="GET", max_length=12)
    url: str = Field(min_length=4, max_length=2000)
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    json_body: Any | None = None
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)


class BrowserInspectRequest(BaseModel):
    session_id: str
    url: str = Field(min_length=4, max_length=2000)


async def _load_session_bundle(
    db: AsyncSession, session_id: str, api_key: ApiKey
) -> tuple[Website, SessionRecord, dict[str, Any]]:
    row = (
        await db.execute(
            select(SessionRecord, Website, EncryptedCredential)
            .join(Website, SessionRecord.website_id == Website.id)
            .outerjoin(EncryptedCredential, EncryptedCredential.session_id == SessionRecord.id)
            .where(SessionRecord.id == session_id)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")

    session_record, website, cred = row
    check_website_permission(api_key, website.slug)

    bundle: dict[str, Any] = {}
    if cred is not None:
        vault = get_vault()
        bundle = vault.decrypt_json(cred.nonce, cred.ciphertext, aad=f"{website.id}:{session_record.id}")
    return website, session_record, bundle


@router.post("/http/request")
async def execute_fast_http(
    payload: HttpEngineRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    website, _, bundle = await _load_session_bundle(db, payload.session_id, api_key)
    result = await http_engine.execute(
        method=payload.method,
        url=payload.url,
        secret_bundle=bundle,
        headers=payload.headers,
        params=payload.params,
        json_body=payload.json_body,
        timeout_seconds=payload.timeout_seconds,
    )

    db.add(
        RequestLog(
            api_key_id=api_key.id,
            website_id=website.id,
            operation=f"{payload.method.upper()} {payload.url[:80]}",
            tier="http",
            status_code=result.status_code,
            latency_ms=result.latency_ms,
        )
    )
    await db.commit()

    return {
        "success": result.classification == "ok",
        "classification": result.classification,
        "status_code": result.status_code,
        "latency_ms": result.latency_ms,
        "data": result.json_data if result.json_data is not None else result.body_text[:4000],
    }


@router.post("/browser/inspect")
async def inspect_with_browser(
    payload: BrowserInspectRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    website, _, bundle = await _load_session_bundle(db, payload.session_id, api_key)
    context, page = await browser_pool.inspect_page(
        url=payload.url,
        secret_bundle=bundle,
        base_url=website.base_url,
    )
    try:
        semantic_map = await extract_semantic_map(page)
    finally:
        await context.close()

    return {
        "success": True,
        "website": website.slug,
        "semantic_map": semantic_map,
    }
