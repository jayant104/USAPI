"""Verification Center engine: one-time jobs and live CDP screencast sessions."""

from __future__ import annotations

import asyncio
import os
import secrets
import threading
import webbrowser
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import VerificationJob, utcnow
from app.engines.alarm import alarm_manager

_event_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()


def subscribe_events() -> asyncio.Queue[dict[str, Any]]:
    """Register a WebSocket subscriber queue for live verification notifications."""
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
    _event_subscribers.add(q)
    return q


def unsubscribe_events(q: asyncio.Queue[dict[str, Any]]) -> None:
    """Remove a WebSocket subscriber queue."""
    _event_subscribers.discard(q)


def broadcast_event(event: dict[str, Any]) -> None:
    """Push a verification event to all connected dashboard/UI subscribers."""
    for q in list(_event_subscribers):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


def _should_auto_open() -> bool:
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return os.getenv("USAPI_AUTO_OPEN_VERIFY", "true").strip().lower() not in ("0", "false", "no", "off")


async def create_verification_job(
    db: AsyncSession,
    website_id: str,
    session_id: str,
    target_url: str,
    verification_type: str = "human_action",
    ttl_seconds: int = 300,
) -> VerificationJob:
    """Create and persist a one-time verification job."""
    job = VerificationJob(
        website_id=website_id,
        session_id=session_id,
        token=secrets.token_urlsafe(24),
        verification_type=verification_type,
        status="pending",
        target_url=target_url,
        expires_at=utcnow() + timedelta(seconds=ttl_seconds),
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    alarm_manager.start(job.token)
    broadcast_event(
        {
            "type": "verification_required",
            "id": job.id,
            "token": job.token,
            "verification_url": f"/verify/{job.token}",
            "verification_type": job.verification_type,
            "target_url": job.target_url,
        }
    )
    if not _event_subscribers and _should_auto_open():
        port = os.getenv("PORT", "8000")
        url = f"http://127.0.0.1:{port}/verify/{job.token}"
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    return job


def is_job_expired(job: VerificationJob) -> bool:
    expires = job.expires_at
    now = utcnow()
    if expires.tzinfo is None:
        now = now.replace(tzinfo=None)
    return now > expires


def build_verification_payload(job: VerificationJob, ttl_seconds: int = 300) -> dict[str, Any]:
    return {
        "id": job.id,
        "type": job.verification_type,
        "status": job.status,
        "verification_url": f"/verify/{job.token}",
        "expires_in": ttl_seconds,
    }
