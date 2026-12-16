"""Verification Center REST + Live CDP WebSocket + Built-in Verify Page."""

from __future__ import annotations

import asyncio
import base64
import re
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import check_website_permission, require_api_key
from app.core.ssrf import validate_outbound_url
from app.core.vault import get_vault
from app.db.models import (
    ApiKey,
    EncryptedCredential,
    SessionRecord,
    VerificationJob,
    Website,
    utcnow,
)
from app.db.session import AsyncSessionLocal, get_db
from app.engines.alarm import alarm_manager
from app.engines.browser_engine import browser_pool
from app.engines.verification_engine import (
    broadcast_event,
    build_verification_payload,
    create_verification_job,
    is_job_expired,
    subscribe_events,
    unsubscribe_events,
)
from app.engines.web_engine import interact_steps, upload_and_get_links

router = APIRouter(tags=["verification-center"])

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _validate_token(token: str) -> str:
    if not _TOKEN_RE.match(token):
        raise HTTPException(status_code=400, detail="Invalid verification token format.")
    return token


class CreateVerificationRequest(BaseModel):
    session_id: str
    target_url: str = Field(min_length=4, max_length=1000)
    verification_type: str = Field(default="human_action", max_length=40)
    ttl_seconds: int = Field(default=300, ge=30, le=1800)


class VerificationResponse(BaseModel):
    id: str
    website_id: str
    session_id: str
    verification_type: str
    status: str
    target_url: str
    expires_at: datetime
    created_at: datetime


@router.post("/v1/verifications", status_code=status.HTTP_201_CREATED)
async def create_verification(
    payload: CreateVerificationRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, Any]:
    row = (
        await db.execute(
            select(SessionRecord, Website)
            .join(Website, SessionRecord.website_id == Website.id)
            .where(SessionRecord.id == payload.session_id)
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Session not found.")
    session_record, website = row
    check_website_permission(api_key, website.slug)
    validate_outbound_url(payload.target_url)

    session_record.status = "verification_required"
    job = await create_verification_job(
        db=db,
        website_id=website.id,
        session_id=session_record.id,
        target_url=payload.target_url,
        verification_type=payload.verification_type,
        ttl_seconds=payload.ttl_seconds,
    )
    return {
        "success": True,
        "verification": build_verification_payload(job, ttl_seconds=payload.ttl_seconds),
    }


@router.get("/v1/verifications", response_model=list[VerificationResponse])
async def list_verifications(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_api_key)],
) -> list[VerificationResponse]:
    result = await db.execute(select(VerificationJob).order_by(VerificationJob.created_at.desc()))
    return [VerificationResponse.model_validate(j, from_attributes=True) for j in result.scalars().all()]


@router.get("/v1/verifications/{job_id}", response_model=VerificationResponse)
async def get_verification(
    job_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_api_key)],
) -> VerificationResponse:
    job = (await db.execute(select(VerificationJob).where(VerificationJob.id == job_id))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Verification job not found.")
    return VerificationResponse.model_validate(job, from_attributes=True)


@router.post("/v1/verifications/{token}/complete")
async def complete_verification(
    token: str,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Mark a one-time verification job complete and restore session status."""
    _validate_token(token)
    job = (await db.execute(select(VerificationJob).where(VerificationJob.token == token))).scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Invalid verification token.")
    if job.status != "pending":
        raise HTTPException(status_code=409, detail=f"Verification job already '{job.status}'.")
    if is_job_expired(job):
        job.status = "expired"
        await db.commit()
        raise HTTPException(status_code=410, detail="Verification link expired.")

    session_record = (
        await db.execute(select(SessionRecord).where(SessionRecord.id == job.session_id))
    ).scalar_one_or_none()
    if session_record:
        session_record.status = "active"
        session_record.last_validated_at = utcnow()

    job.status = "completed"
    await db.commit()
    alarm_manager.stop(job.token)
    broadcast_event({"type": "verification_completed", "id": job.id, "token": job.token})
    return {
        "success": True,
        "status": "session_restored",
        "verification_id": job.id,
        "resumable": True,
    }


@router.websocket("/v1/verifications/events")
async def verification_events_ws(websocket: WebSocket) -> None:
    """Global WebSocket stream pushing pending verification popups without page reload."""
    await websocket.accept()
    queue = subscribe_events()
    try:
        async with AsyncSessionLocal() as db:
            pending_jobs = (
                await db.execute(
                    select(VerificationJob)
                    .where(VerificationJob.status == "pending")
                    .order_by(VerificationJob.created_at.desc())
                    .limit(5)
                )
            ).scalars().all()
            for pjob in pending_jobs:
                if not is_job_expired(pjob):
                    await websocket.send_json(
                        {
                            "type": "verification_required",
                            "id": pjob.id,
                            "token": pjob.token,
                            "verification_url": f"/verify/{pjob.token}",
                            "verification_type": pjob.verification_type,
                            "target_url": pjob.target_url,
                        }
                    )

        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), timeout=25.0)
                await websocket.send_json(ev)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
    finally:
        unsubscribe_events(queue)


@router.websocket("/v1/verifications/ws/{token}")
async def verification_live_ws(websocket: WebSocket, token: str) -> None:
    """Live CDP Screencast over WebSocket for human-in-the-loop CAPTCHA/OTP verification."""
    if not _TOKEN_RE.match(token):
        await websocket.close(code=1008)
        return
    origin = websocket.headers.get("origin")
    if origin:
        allowed = set(get_settings().cors_origin_list)
        host = websocket.headers.get("host", "")
        parsed_origin = urlparse(origin)
        if origin not in allowed and parsed_origin.netloc != host:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(VerificationJob, Website, SessionRecord, EncryptedCredential)
                .join(Website, VerificationJob.website_id == Website.id)
                .join(SessionRecord, VerificationJob.session_id == SessionRecord.id)
                .outerjoin(EncryptedCredential, EncryptedCredential.session_id == SessionRecord.id)
                .where(VerificationJob.token == token)
            )
        ).first()

    if not row:
        await websocket.send_json({"type": "error", "message": "Invalid verification token."})
        await websocket.close()
        return

    job, website, session_record, cred = row
    if job.status != "pending" or is_job_expired(job):
        await websocket.send_json({"type": "error", "message": "Verification job expired or already completed."})
        await websocket.close()
        return

    bundle: dict[str, Any] = {}
    if cred is not None:
        bundle = get_vault().decrypt_json(cred.nonce, cred.ciphertext, aad=f"{website.id}:{session_record.id}")

    parked_entry = browser_pool.get_parked(token)
    is_parked = parked_entry is not None
    if is_parked and parked_entry is not None:
        context = parked_entry["context"]
        page = parked_entry["page"]
    else:
        context, page = await browser_pool.inspect_page(
            url=job.target_url,
            secret_bundle=bundle,
            base_url=website.base_url,
            profile_key=session_record.id,
        )
    active_page = page
    active_cdp: Any = None

    async def _send_snapshot() -> None:
        try:
            raw = await active_page.screenshot(type="jpeg", quality=75)
            await websocket.send_json({"type": "frame", "data": base64.b64encode(raw).decode("ascii")})
        except Exception:
            pass

    async def _attach_stream(target_page: Any) -> None:
        nonlocal active_page, active_cdp
        if active_cdp is not None:
            try:
                await active_cdp.send("Page.stopScreencast")
            except Exception:
                pass
            try:
                await active_cdp.detach()
            except Exception:
                pass
            active_cdp = None

        active_page = target_page
        try:
            await active_page.set_viewport_size({"width": 1280, "height": 800})
        except Exception:
            pass

        new_cdp = await context.new_cdp_session(active_page)
        active_cdp = new_cdp

        async def on_screencast_frame(params: dict[str, Any]) -> None:
            try:
                await websocket.send_json({"type": "frame", "data": params["data"]})
                await new_cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
            except Exception:
                pass

        new_cdp.on("Page.screencastFrame", lambda params: asyncio.create_task(on_screencast_frame(params)))
        await new_cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 75, "maxWidth": 1280, "maxHeight": 800})
        await _send_snapshot()

    def _on_new_popup_page(new_page: Any) -> None:
        async def _switch() -> None:
            try:
                await new_page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            await _attach_stream(new_page)

        def _on_popup_close(_: Any) -> None:
            fallback = next((p for p in reversed(context.pages) if not p.is_closed()), page)
            if not fallback.is_closed():
                asyncio.create_task(_attach_stream(fallback))

        new_page.on("close", _on_popup_close)
        asyncio.create_task(_switch())

    context.on("page", _on_new_popup_page)
    await _attach_stream(page)

    completed_done = False
    try:
        while True:
            msg = await websocket.receive_json()
            action = msg.get("action")
            # Stop repeating verification alarm as soon as the user interacts in any way
            if action in ("user_active", "click", "wheel", "type", "key", "refresh", "complete"):
                alarm_manager.stop(token)
            if action == "user_active":
                continue
            elif action == "click":
                await active_page.mouse.click(float(msg["x"]), float(msg["y"]))
                await asyncio.sleep(0.15)
                await _send_snapshot()
                await asyncio.sleep(0.6)
                await _send_snapshot()
            elif action == "wheel":
                await active_page.mouse.wheel(float(msg.get("dx", 0)), float(msg.get("dy", 0)))
                await asyncio.sleep(0.1)
                await _send_snapshot()
            elif action == "type":
                await active_page.keyboard.type(str(msg.get("text", "")))
                await asyncio.sleep(0.1)
                await _send_snapshot()
            elif action == "key":
                await active_page.keyboard.press(str(msg.get("key", "Enter")))
                await asyncio.sleep(0.15)
                await _send_snapshot()
                await asyncio.sleep(0.6)
                await _send_snapshot()
            elif action == "refresh":
                await _send_snapshot()
            elif action == "complete":
                new_state = await context.storage_state()
                async with AsyncSessionLocal() as db:
                    s_rec = (
                        await db.execute(select(SessionRecord).where(SessionRecord.id == session_record.id))
                    ).scalar_one()
                    c_rec = (
                        await db.execute(
                            select(EncryptedCredential).where(EncryptedCredential.session_id == session_record.id)
                        )
                    ).scalar_one_or_none()
                    j_rec = (
                        await db.execute(select(VerificationJob).where(VerificationJob.id == job.id))
                    ).scalar_one()

                    updated_bundle = dict(bundle)
                    updated_bundle["storage_state"] = new_state
                    updated_bundle["cookies"] = new_state.get("cookies", [])
                    nonce, ct = get_vault().encrypt_json(
                        updated_bundle, aad=f"{website.id}:{session_record.id}"
                    )
                    if c_rec:
                        c_rec.nonce = nonce
                        c_rec.ciphertext = ct
                    else:
                        db.add(EncryptedCredential(session_id=session_record.id, nonce=nonce, ciphertext=ct))

                    s_rec.status = "active"
                    s_rec.cookie_count = len(updated_bundle["cookies"])
                    s_rec.last_validated_at = utcnow()
                    j_rec.status = "completed"
                    await db.commit()

                completed_done = True
                resume_result = None
                resumed = False
                if is_parked:
                    popped = browser_pool.pop_parked(token)
                    rstate = (popped or {}).get("resume_state", {})
                    remaining_steps = rstate.get("remaining_steps") or []
                    if rstate.get("action") == "upload" and rstate.get("upload_params"):
                        resumed = True
                        resume_result = await upload_and_get_links(
                            url=active_page.url,
                            resume_existing=(context, page),
                            **rstate["upload_params"],
                        )
                        resume_result.pop("_parked", None)
                    elif remaining_steps:
                        resumed = True
                        resume_result = await interact_steps(
                            url=active_page.url,
                            steps=remaining_steps,
                            resume_existing=(context, page, remaining_steps),
                        )
                        resume_result.pop("_parked", None)

                await websocket.send_json(
                    {
                        "type": "completed",
                        "status": "session_restored",
                        "resumed": resumed,
                        "resume_result": resume_result,
                    }
                )
                broadcast_event({"type": "verification_completed", "id": job.id, "token": token})
                break
    except WebSocketDisconnect:
        pass
    finally:
        try:
            if active_cdp is not None:
                await active_cdp.send("Page.stopScreencast")
        except Exception:
            pass
        if not is_parked or completed_done:
            try:
                await context.close()
            except Exception:
                pass


@router.get("/verify/{token}", response_class=HTMLResponse)
async def verification_page(token: str) -> str:
    """Built-in interactive Live Verification Center page."""
    _validate_token(token)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>USAPI Verification Center</title>
  <style>
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:#0f172a; color:#e2e8f0; font-family:system-ui,sans-serif; display:flex; flex-direction:column; align-items:center; padding:16px; gap:12px; }}
    .bar {{ width:100%; max-width:1280px; display:flex; gap:12px; align-items:center; justify-content:space-between; background:#1e293b; padding:10px 16px; border-radius:10px; border:1px solid #334155; }}
    .bottom-bar {{ width:100%; max-width:1280px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between; background:#1e293b; padding:12px 16px; border-radius:10px; border:1px solid #334155; }}
    .input-group {{ display:flex; gap:8px; flex:1; min-width:260px; }}
    input[type="text"] {{ flex:1; background:#0f172a; color:#f8fafc; border:1px solid #475569; border-radius:8px; padding:9px 12px; font-size:14px; }}
    button {{ background:#0284c7; color:#fff; border:none; padding:10px 16px; border-radius:8px; font-weight:600; cursor:pointer; font-size:14px; }}
    button:hover {{ filter:brightness(1.1); }}
    button.done {{ background:#16a34a; font-size:15px; padding:11px 22px; }}
    button.secondary {{ background:#334155; }}
    canvas {{ border:2px solid #38bdf8; border-radius:8px; width:100%; max-width:1280px; height:auto; aspect-ratio:1280/800; cursor:pointer; background:#020617; outline:none; }}
    #status {{ color:#38bdf8; font-size:14px; }}
  </style>
</head>
<body>
  <div class="bar">
    <div><strong>USAPI Live Verification</strong> &nbsp;|&nbsp; <span id="status">Connecting to live browser...</span></div>
    <button id="refresh-top" class="secondary" type="button">Refresh View</button>
  </div>
  <canvas id="view" width="1280" height="800" tabindex="0"></canvas>
  <div class="bottom-bar">
    <div class="input-group">
      <input id="quick-text" type="text" placeholder="Type or paste OTP / password / text here, then click Send Text..." />
      <button id="send-text" class="secondary" type="button">Send Text</button>
      <button id="send-enter" class="secondary" type="button">Enter</button>
    </div>
    <button id="done" class="done" type="button">Done — Save &amp; Continue Backend</button>
  </div>
  <script>
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${{proto}}//${{location.host}}/v1/verifications/ws/{token}`);
    const canvas = document.getElementById('view');
    const ctx = canvas.getContext('2d');
    const statusEl = document.getElementById('status');
    const quickText = document.getElementById('quick-text');

    ws.onopen = () => {{
      statusEl.textContent = 'Connected — click screen below to interact, then click Done';
      canvas.focus();
    }};
    function notifyUserActive() {{
      if (ws.readyState === WebSocket.OPEN) {{
        ws.send(JSON.stringify({{ action: 'user_active' }}));
      }}
    }}
    window.addEventListener('pointerdown', notifyUserActive, {{ once: true }});
    window.addEventListener('keydown', notifyUserActive, {{ once: true }});
    ws.onmessage = (ev) => {{
      const msg = JSON.parse(ev.data);
      if (msg.type === 'frame') {{
        const img = new Image();
        img.onload = () => ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        img.src = 'data:image/jpeg;base64,' + msg.data;
      }} else if (msg.type === 'completed') {{
        statusEl.textContent = msg.resumed
          ? 'Done! Session saved & backend resumed remaining steps. You can close this tab.'
          : 'Done! Session saved & restored. You can close this tab.';
        document.getElementById('done').disabled = true;
      }} else if (msg.type === 'error') {{
        statusEl.textContent = 'Error: ' + msg.message;
      }}
    }};
    canvas.addEventListener('click', (e) => {{
      canvas.focus();
      const r = canvas.getBoundingClientRect();
      const x = ((e.clientX - r.left) / r.width) * canvas.width;
      const y = ((e.clientY - r.top) / r.height) * canvas.height;
      ws.send(JSON.stringify({{ action: 'click', x, y }}));
    }});
    canvas.addEventListener('wheel', (e) => {{
      e.preventDefault();
      ws.send(JSON.stringify({{ action: 'wheel', dx: e.deltaX, dy: e.deltaY }}));
    }}, {{ passive: false }});
    canvas.addEventListener('keydown', (e) => {{
      if (e.ctrlKey || e.metaKey) return;
      if (e.key === ' ' || e.key === 'Backspace' || e.key === 'Tab' || e.key === 'Enter' || e.key.startsWith('Arrow')) {{
        e.preventDefault();
      }}
      if (e.key.length === 1) ws.send(JSON.stringify({{ action: 'type', text: e.key }}));
      else ws.send(JSON.stringify({{ action: 'key', key: e.key }}));
    }});
    document.getElementById('refresh-top').onclick = () => ws.send(JSON.stringify({{ action: 'refresh' }}));
    document.getElementById('send-text').onclick = () => {{
      if (quickText.value) {{
        ws.send(JSON.stringify({{ action: 'type', text: quickText.value }}));
        quickText.value = '';
        canvas.focus();
      }}
    }};
    document.getElementById('send-enter').onclick = () => {{
      ws.send(JSON.stringify({{ action: 'key', key: 'Enter' }}));
      canvas.focus();
    }};
    document.getElementById('done').onclick = () => {{
      statusEl.textContent = 'Saving session & resuming backend...';
      ws.send(JSON.stringify({{ action: 'complete' }}));
    }};
  </script>
</body>
</html>"""
