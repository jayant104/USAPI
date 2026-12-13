"""Unified Universal Web API endpoint: POST /v1/web."""

from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.executor import find_operation, run_adapter_operation
from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import (
    AdapterSpec,
    ApiKey,
    EncryptedCredential,
    RequestLog,
    SessionRecord,
    Website,
)
from app.db.session import get_db
from app.engines.http_engine import http_engine
from app.engines.verification_engine import build_verification_payload, create_verification_job
from app.engines.web_engine import (
    download_file,
    extract_from_html,
    interact_steps,
    research_batch,
    upload_and_get_links,
)

router = APIRouter(tags=["universal-web"])


class UniversalWebRequest(BaseModel):
    action: Literal["extract", "research_batch", "interact", "upload", "download", "api"]
    website: str | None = None
    url: str | None = None
    urls: list[str] = Field(default_factory=list, max_length=50)
    fields: list[str] = Field(default_factory=lambda: ["title", "phones", "emails", "links", "text"])
    steps: list[dict[str, Any]] = Field(default_factory=list, max_length=25)
    file_path: str | None = None
    target: str | None = None
    submit_selector: str | None = None
    filename: str | None = None
    operation: str | None = None
    query: dict[str, Any] = Field(default_factory=dict)
    body: Any | None = None
    wait_ms: int = Field(default=3000, ge=200, le=30000)


async def _load_site_context(
    db: AsyncSession, api_key: ApiKey, slug: str | None
) -> tuple[Website | None, SessionRecord | None, AdapterSpec | None, dict[str, Any] | None]:
    if not slug:
        return None, None, None, None
    check_website_permission(api_key, slug)

    row = (
        await db.execute(
            select(Website, AdapterSpec)
            .outerjoin(AdapterSpec, AdapterSpec.website_id == Website.id)
            .where(Website.slug == slug)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Website '{slug}' not found.")
    website, adapter = row

    ses_row = (
        await db.execute(
            select(SessionRecord, EncryptedCredential)
            .join(EncryptedCredential, EncryptedCredential.session_id == SessionRecord.id)
            .where(SessionRecord.website_id == website.id, SessionRecord.status == "active")
            .order_by(SessionRecord.created_at.desc())
        )
    ).first()
    if not ses_row:
        return website, None, adapter, None

    session_record, cred = ses_row
    bundle = get_vault().decrypt_json(cred.nonce, cred.ciphertext, aad=f"{website.id}:{session_record.id}")
    return website, session_record, adapter, bundle


async def execute_universal_web(
    payload: UniversalWebRequest,
    db: AsyncSession,
    api_key: ApiKey,
) -> dict[str, Any]:
    website, session_record, adapter, bundle = await _load_site_context(db, api_key, payload.website)
    target_url = payload.url or (website.base_url if website else None)

    if payload.action == "extract":
        if not target_url:
            raise HTTPException(status_code=400, detail="Provide 'url' or 'website' for extract.")
        res = await http_engine.execute(method="GET", url=target_url, secret_bundle=bundle)
        if res.classification == "verification_required" and website and session_record:
            session_record.status = "verification_required"
            job = await create_verification_job(db, website.id, session_record.id, target_url)
            return {
                "success": False,
                "action": "extract",
                "engine": "http",
                "latency_ms": res.latency_ms,
                "data": None,
                "verification": build_verification_payload(job),
            }
        data = extract_from_html(res.body_text, target_url, fields=payload.fields)
        db.add(
            RequestLog(
                api_key_id=api_key.id,
                website_id=website.id if website else None,
                operation="web:extract",
                tier="http",
                status_code=res.status_code,
                latency_ms=res.latency_ms,
            )
        )
        await db.commit()
        return {
            "success": res.classification == "ok",
            "action": "extract",
            "engine": "http",
            "latency_ms": res.latency_ms,
            "data": data,
            "verification": None,
        }

    if payload.action == "research_batch":
        if not payload.urls:
            raise HTTPException(status_code=400, detail="Provide 'urls' list for research_batch.")
        started = time.perf_counter()
        results = await research_batch(payload.urls, fields=payload.fields, secret_bundle=bundle)
        total_ms = int((time.perf_counter() - started) * 1000)
        return {
            "success": True,
            "action": "research_batch",
            "engine": "http_parallel",
            "latency_ms": total_ms,
            "data": {"count": len(results), "results": results},
            "verification": None,
        }

    if payload.action == "download":
        if not target_url:
            raise HTTPException(status_code=400, detail="Provide 'url' for download.")
        dl = await download_file(target_url, secret_bundle=bundle, filename=payload.filename)
        return {
            "success": dl["success"],
            "action": "download",
            "engine": "http",
            "latency_ms": dl["latency_ms"],
            "data": dl,
            "verification": None,
        }

    if payload.action == "upload":
        if not target_url or not payload.file_path:
            raise HTTPException(status_code=400, detail="Provide 'url' (or 'website') and 'file_path' for upload.")
        try:
            up = await upload_and_get_links(
                url=target_url,
                file_path=payload.file_path,
                secret_bundle=bundle,
                base_url=website.base_url if website else target_url,
                target_selector=payload.target,
                submit_selector=payload.submit_selector,
                wait_ms=payload.wait_ms,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {
            "success": up["success"],
            "action": "upload",
            "engine": "browser",
            "latency_ms": up["latency_ms"],
            "data": up,
            "verification": None,
        }

    if payload.action == "interact":
        if not target_url:
            raise HTTPException(status_code=400, detail="Provide 'url' or 'website' for interact.")
        inter = await interact_steps(
            url=target_url,
            steps=payload.steps,
            secret_bundle=bundle,
            base_url=website.base_url if website else target_url,
        )
        return {
            "success": inter["success"],
            "action": "interact",
            "engine": "browser",
            "latency_ms": inter["latency_ms"],
            "data": inter,
            "verification": None,
        }

    if payload.action == "api":
        if not website or not adapter or not payload.operation:
            raise HTTPException(status_code=400, detail="Provide 'website' and 'operation' for api action.")
        op = find_operation(adapter.yaml_spec, payload.operation)
        if not op:
            raise HTTPException(status_code=404, detail=f"Operation '{payload.operation}' not found.")
        res = await run_adapter_operation(
            op=op,
            secret_bundle=bundle or {},
            query_overrides=payload.query,
            body_overrides=payload.body,
        )
        return {
            "success": res.classification == "ok",
            "action": "api",
            "engine": "http",
            "latency_ms": res.latency_ms,
            "data": res.json_data if res.json_data is not None else res.body_text[:4000],
            "verification": None,
        }

    raise HTTPException(status_code=400, detail=f"Unsupported action '{payload.action}'.")


@router.post("/v1/web")
async def universal_web_endpoint(
    payload: UniversalWebRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    return await execute_universal_web(payload, db, api_key)
