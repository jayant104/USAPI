"""Discovery import (Extension -> USAPI) and dynamic /v1/site/{slug}/{operation} gateway."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.compiler import compile_adapter_yaml, generate_openapi_spec
from app.adapters.executor import find_operation, list_operations, run_adapter_operation
from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import (
    AdapterSpec,
    ApiKey,
    EncryptedCredential,
    RequestLog,
    SessionRecord,
    Website,
    utcnow,
)
from app.db.session import get_db
from app.engines.verification_engine import build_verification_payload, create_verification_job

router = APIRouter(tags=["discovery-and-gateway"])


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "site"


class DiscoveryWebsite(BaseModel):
    name: str
    base_url: str
    domain: str | None = None
    slug: str | None = None


class DiscoverySession(BaseModel):
    label: str = "chrome-extension"
    auth_method: str = "extension_import"
    user_agent: str | None = None
    cookies: list[dict[str, Any]] = Field(default_factory=list)
    local_storage: dict[str, str] = Field(default_factory=dict)
    session_storage: dict[str, str] = Field(default_factory=dict)
    storage_state: dict[str, Any] | None = None


class DiscoveryImportRequest(BaseModel):
    website: DiscoveryWebsite
    session: DiscoverySession
    discovered_apis: list[dict[str, Any]] = Field(default_factory=list)
    semantic_map: dict[str, Any] = Field(default_factory=dict)
    page_snapshot: dict[str, Any] = Field(default_factory=dict)


@router.post("/v1/discovery/import", status_code=status.HTTP_201_CREATED)
async def import_from_extension(
    payload: DiscoveryImportRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    parsed = urlparse(payload.website.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Invalid website.base_url.")

    domain = payload.website.domain or parsed.hostname or parsed.netloc
    slug = _slugify(payload.website.slug or domain)
    check_website_permission(api_key, slug)

    website = (await db.execute(select(Website).where(Website.slug == slug))).scalar_one_or_none()
    if not website:
        website = Website(
            slug=slug,
            name=payload.website.name[:120],
            domain=domain,
            base_url=payload.website.base_url.rstrip("/"),
            adapter_type="auto",
            status="connected",
        )
        db.add(website)
        await db.flush()

    session_record = SessionRecord(
        website_id=website.id,
        label=payload.session.label,
        auth_method=payload.session.auth_method,
        status="active",
        user_agent=payload.session.user_agent,
        cookie_count=len(payload.session.cookies),
        last_validated_at=utcnow(),
    )
    db.add(session_record)
    await db.flush()

    bundle = {
        "cookies": payload.session.cookies,
        "local_storage": payload.session.local_storage,
        "session_storage": payload.session.session_storage,
        "storage_state": payload.session.storage_state,
        "user_agent": payload.session.user_agent,
    }
    nonce, ciphertext = get_vault().encrypt_json(bundle, aad=f"{website.id}:{session_record.id}")
    db.add(EncryptedCredential(session_id=session_record.id, nonce=nonce, ciphertext=ciphertext))

    yaml_spec, ops = compile_adapter_yaml(slug, website.base_url, payload.discovered_apis)
    stored_map = dict(payload.semantic_map)
    if payload.page_snapshot:
        stored_map["page_snapshot"] = payload.page_snapshot
    adapter = (
        await db.execute(select(AdapterSpec).where(AdapterSpec.website_id == website.id))
    ).scalar_one_or_none()
    if adapter:
        adapter.yaml_spec = yaml_spec
        adapter.semantic_map_json = json.dumps(stored_map)
        adapter.operation_count = len(ops)
    else:
        db.add(
            AdapterSpec(
                website_id=website.id,
                yaml_spec=yaml_spec,
                semantic_map_json = json.dumps(stored_map),
                operation_count=len(ops),
            )
        )

    await db.commit()
    return {
        "success": True,
        "website": {"id": website.id, "slug": website.slug, "domain": website.domain},
        "session_id": session_record.id,
        "operations_compiled": len(ops),
        "operations": [op["name"] for op in ops],
        "openapi_url": f"/v1/site/{slug}/openapi.json",
    }


@router.get("/v1/site/{slug}/operations")
async def get_site_operations(
    slug: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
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
    ops = list_operations(adapter.yaml_spec) if adapter else []
    semantic_map = json.loads(adapter.semantic_map_json) if adapter else {}
    return {
        "website": website.slug,
        "operations": ops,
        "semantic_map": semantic_map,
    }


@router.get("/v1/site/{slug}/snapshot")
async def get_site_snapshot(
    slug: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    """Return the latest live page snapshot (text, phones, emails) captured by the extension."""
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
    data = json.loads(adapter.semantic_map_json) if adapter else {}
    return {
        "website": website.slug,
        "snapshot": data.get("page_snapshot", {}),
    }


@router.get("/v1/site/{slug}/openapi.json")
async def get_site_openapi(
    slug: str,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    row = (
        await db.execute(
            select(Website, AdapterSpec)
            .join(AdapterSpec, AdapterSpec.website_id == Website.id)
            .where(Website.slug == slug)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Adapter for '{slug}' not found.")
    website, adapter = row
    return generate_openapi_spec(website.slug, website.base_url, adapter.yaml_spec)


@router.api_route("/v1/site/{slug}/{operation}", methods=["GET", "POST"])
async def execute_site_operation(
    slug: str,
    operation: str,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    check_website_permission(api_key, slug)

    row = (
        await db.execute(
            select(Website, AdapterSpec)
            .join(AdapterSpec, AdapterSpec.website_id == Website.id)
            .where(Website.slug == slug)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail=f"Website '{slug}' or adapter not found.")
    website, adapter = row

    op = find_operation(adapter.yaml_spec, operation)
    if not op:
        raise HTTPException(status_code=404, detail=f"Operation '{operation}' not found on '{slug}'.")

    ses_row = (
        await db.execute(
            select(SessionRecord, EncryptedCredential)
            .join(EncryptedCredential, EncryptedCredential.session_id == SessionRecord.id)
            .where(SessionRecord.website_id == website.id, SessionRecord.status == "active")
            .order_by(SessionRecord.created_at.desc())
        )
    ).first()
    if not ses_row:
        raise HTTPException(status_code=409, detail=f"No active session available for '{slug}'.")
    session_record, cred = ses_row
    bundle = get_vault().decrypt_json(cred.nonce, cred.ciphertext, aad=f"{website.id}:{session_record.id}")

    query_overrides = dict(request.query_params)
    body_overrides = None
    if request.method == "POST":
        try:
            body_overrides = await request.json()
        except Exception:
            body_overrides = None

    result = await run_adapter_operation(
        op=op,
        secret_bundle=bundle,
        query_overrides=query_overrides,
        body_overrides=body_overrides,
    )

    db.add(
        RequestLog(
            api_key_id=api_key.id,
            website_id=website.id,
            operation=operation,
            tier="http",
            status_code=result.status_code,
            latency_ms=result.latency_ms,
        )
    )
    if result.classification == "verification_required":
        session_record.status = "verification_required"
        job = await create_verification_job(
            db=db,
            website_id=website.id,
            session_id=session_record.id,
            target_url=str(op["url"]),
            verification_type="human_action",
        )
        return {
            "success": False,
            "status": "verification_required",
            "website": slug,
            "operation": operation,
            "verification": build_verification_payload(job),
        }

    await db.commit()

    return {
        "success": result.classification == "ok",
        "website": slug,
        "operation": operation,
        "classification": result.classification,
        "status_code": result.status_code,
        "latency_ms": result.latency_ms,
        "data": result.json_data if result.json_data is not None else result.body_text[:4000],
    }
