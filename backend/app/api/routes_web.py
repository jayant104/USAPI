"""Unified Universal Web API endpoint: POST /v1/web."""

from __future__ import annotations

import json
import re
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.executor import find_operation, list_operations, run_adapter_operation
from app.adapters.skills import find_skill, upsert_skill
from app.core.security import check_website_permission, require_api_key
from app.core.vault import get_vault
from app.db.models import (
    AdapterSpec,
    ApiKey,
    EncryptedCredential,
    RequestLog,
    SessionRecord,
    SiteSkill,
    Website,
)
from app.db.session import get_db
from app.engines.browser_engine import browser_pool
from app.engines.guard import attach_network_watcher, inspect_page_interruption
from app.engines.http_engine import http_engine
from app.engines.inspector_engine import extract_semantic_map
from app.engines.verification_engine import build_verification_payload, create_verification_job
from app.engines.web_engine import (
    download_file,
    extract_from_html,
    interact_steps,
    research_batch,
    upload_and_get_links,
)

router = APIRouter(tags=["universal-web"])


async def _park_if_needed(
    db: AsyncSession,
    res: dict[str, Any],
    website: Website | None,
    session_record: SessionRecord | None,
    target_url: str,
    action_name: str,
    extra_resume_state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Create a VerificationJob and park the live browser page when human verification is needed."""
    parked_tuple = res.pop("_parked", None)
    if res.get("status") != "verification_required" or not website or not session_record:
        if parked_tuple:
            try:
                await parked_tuple[0].close()
            except Exception:
                pass
        return None

    session_record.status = "verification_required"
    vtype = str(res.get("verification_kind") or "human_action")
    job = await create_verification_job(
        db,
        website.id,
        session_record.id,
        res.get("final_url") or target_url,
        verification_type=vtype,
    )
    if parked_tuple:
        ctx, pg, remaining_steps = parked_tuple
        rstate: dict[str, Any] = {
            "action": action_name,
            "url": res.get("final_url") or target_url,
            "remaining_steps": remaining_steps,
        }
        if extra_resume_state:
            rstate.update(extra_resume_state)
        browser_pool.park_page(
            job.token,
            ctx,
            pg,
            ttl_seconds=300,
            resume_state=rstate,
        )
    return build_verification_payload(job)


class UniversalWebRequest(BaseModel):
    action: Literal["extract", "research_batch", "interact", "upload", "download", "api", "auto"]
    website: str | None = None
    goal: str | None = None
    url: str | None = None
    urls: list[str] = Field(default_factory=list, max_length=50)
    fields: list[str] = Field(default_factory=lambda: ["title", "phones", "emails", "links", "text"])
    steps: list[dict[str, Any]] = Field(default_factory=list, max_length=25)
    pre_steps: list[dict[str, Any]] = Field(default_factory=list, max_length=15)
    file_path: str | None = None
    target: str | None = None
    file_chooser_trigger: str | None = None
    submit_selector: str | None = None
    filename: str | None = None
    operation: str | None = None
    query: dict[str, Any] = Field(default_factory=dict)
    body: Any | None = None
    wait_ms: int = Field(default=3000, ge=200, le=30000)
    save_skill: bool = True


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
            .where(
                SessionRecord.website_id == website.id,
                SessionRecord.status.in_(["active", "verification_required"]),
            )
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
                pre_steps=payload.pre_steps,
                file_chooser_trigger=payload.file_chooser_trigger,
                park_on_verification=bool(website and session_record),
                profile_key=session_record.id if session_record else None,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        ver_payload = await _park_if_needed(
            db,
            up,
            website,
            session_record,
            target_url,
            "upload",
            extra_resume_state={
                "upload_params": {
                    "file_path": payload.file_path,
                    "target_selector": payload.target,
                    "submit_selector": payload.submit_selector,
                    "wait_ms": payload.wait_ms,
                    "pre_steps": payload.pre_steps,
                    "file_chooser_trigger": payload.file_chooser_trigger,
                }
            },
        )
        return {
            "success": up["success"],
            "action": "upload",
            "engine": "browser",
            "latency_ms": up["latency_ms"],
            "data": up,
            "verification": ver_payload,
        }

    if payload.action == "interact":
        if not target_url:
            raise HTTPException(status_code=400, detail="Provide 'url' or 'website' for interact.")
        inter = await interact_steps(
            url=target_url,
            steps=payload.steps,
            secret_bundle=bundle,
            base_url=website.base_url if website else target_url,
            park_on_verification=bool(website and session_record),
            profile_key=session_record.id if session_record else None,
        )
        ver_payload = await _park_if_needed(db, inter, website, session_record, target_url, "interact")
        if inter["success"] and payload.save_skill and payload.goal and website:
            await upsert_skill(db, website.id, payload.goal, "interact", target_url, payload.steps)
        return {
            "success": inter["success"],
            "action": "interact",
            "engine": "browser",
            "latency_ms": inter["latency_ms"],
            "data": inter,
            "verification": ver_payload,
        }

    if payload.action == "auto":
        if not payload.goal:
            raise HTTPException(status_code=400, detail="Provide 'goal' for auto action.")
        # 1. Try cached SiteSkill first
        if website:
            skill = await find_skill(db, website.id, payload.goal)
            if skill:
                skill_url = target_url or skill.url or website.base_url
                skill_steps = json.loads(skill.steps_json)
                inter = await interact_steps(
                    url=skill_url,
                    steps=skill_steps,
                    secret_bundle=bundle,
                    base_url=website.base_url,
                    park_on_verification=bool(session_record),
                    profile_key=session_record.id if session_record else None,
                )
                if inter["success"]:
                    skill.success_count += 1
                    await db.commit()
                    return {
                        "success": True,
                        "action": "auto",
                        "engine": "skill_cache",
                        "skill_id": skill.id,
                        "latency_ms": inter["latency_ms"],
                        "data": inter,
                        "verification": None,
                    }
                skill.fail_count += 1
                await db.commit()
                ver_payload = await _park_if_needed(db, inter, website, session_record, skill_url, "interact")
                return {
                    "success": False,
                    "action": "auto",
                    "engine": "skill_cache",
                    "skill_id": skill.id,
                    "latency_ms": inter["latency_ms"],
                    "data": inter,
                    "verification": ver_payload,
                }

        # 2. Try matching compiled XHR API operation
        if website and adapter:
            goal_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", payload.goal.lower())}
            for op in list_operations(adapter.yaml_spec):
                op_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", op["name"].lower())}
                if goal_tokens & op_tokens:
                    res = await run_adapter_operation(
                        op=op,
                        secret_bundle=bundle or {},
                        query_overrides=payload.query,
                        body_overrides=payload.body,
                    )
                    ver_payload = None
                    if res.classification == "verification_required" and session_record:
                        session_record.status = "verification_required"
                        job = await create_verification_job(db, website.id, session_record.id, str(op["url"]))
                        ver_payload = build_verification_payload(job)
                    return {
                        "success": res.classification == "ok",
                        "action": "auto",
                        "engine": "http_adapter",
                        "operation": op["name"],
                        "latency_ms": res.latency_ms,
                        "data": res.json_data if res.json_data is not None else res.body_text[:4000],
                        "verification": ver_payload,
                    }

        # 3. Fallback: inspect page with Tier 2 Semantic DOM Map + 3-Layer Guard
        if not target_url:
            raise HTTPException(status_code=400, detail="Provide 'url' or 'website' for auto discovery.")
        context, page = await browser_pool.inspect_page(
            url=target_url,
            secret_bundle=bundle,
            base_url=website.base_url if website else target_url,
            profile_key=session_record.id if session_record else None,
        )
        tracker = attach_network_watcher(page)
        parked = False
        try:
            status, kind = await inspect_page_interruption(page, tracker=tracker)
            if status == "verification_required":
                res_info: dict[str, Any] = {
                    "status": "verification_required",
                    "verification_kind": kind,
                    "final_url": page.url,
                }
                if website and session_record:
                    parked = True
                    res_info["_parked"] = (context, page, [])
                ver_payload = await _park_if_needed(db, res_info, website, session_record, target_url, "auto")
                return {
                    "success": False,
                    "action": "auto",
                    "engine": "semantic_inspect",
                    "latency_ms": 0,
                    "data": {"status": "verification_required", "verification_kind": kind, "final_url": page.url},
                    "verification": ver_payload,
                }
            smap = await extract_semantic_map(page)
        finally:
            if not parked:
                await context.close()
        return {
            "success": False,
            "action": "auto",
            "engine": "semantic_inspect",
            "latency_ms": 0,
            "data": {"status": "needs_replan", "semantic_map": smap},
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
        ver_payload = None
        if res.classification == "verification_required" and session_record:
            session_record.status = "verification_required"
            job = await create_verification_job(db, website.id, session_record.id, str(op["url"]))
            ver_payload = build_verification_payload(job)
        return {
            "success": res.classification == "ok",
            "action": "api",
            "engine": "http",
            "latency_ms": res.latency_ms,
            "data": res.json_data if res.json_data is not None else res.body_text[:4000],
            "verification": ver_payload,
        }

    raise HTTPException(status_code=400, detail=f"Unsupported action '{payload.action}'.")


@router.post("/v1/web")
async def universal_web_endpoint(
    payload: UniversalWebRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    return await execute_universal_web(payload, db, api_key)


class SaveSkillRequest(BaseModel):
    website: str
    goal: str = Field(min_length=2, max_length=200)
    action_type: str = "interact"
    url: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list, max_length=25)


@router.get("/v1/skills")
async def list_skills(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_api_key)],
    website: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(SiteSkill, Website.slug).join(Website, SiteSkill.website_id == Website.id)
    if website:
        stmt = stmt.where(Website.slug == website)
    rows = (await db.execute(stmt.order_by(SiteSkill.success_count.desc()))).all()
    return [
        {
            "id": sk.id,
            "website": slug,
            "goal": sk.goal,
            "action_type": sk.action_type,
            "url": sk.url,
            "steps": json.loads(sk.steps_json),
            "success_count": sk.success_count,
            "fail_count": sk.fail_count,
        }
        for sk, slug in rows
    ]


@router.post("/v1/skills", status_code=201)
async def save_skill_endpoint(
    payload: SaveSkillRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    website, _, _, _ = await _load_site_context(db, api_key, payload.website)
    assert website is not None
    skill = await upsert_skill(db, website.id, payload.goal, payload.action_type, payload.url, payload.steps)
    return {"id": skill.id, "website": website.slug, "goal": skill.goal, "success_count": skill.success_count}
