"""Tests for fast interruption classification, parked page handoff, and interactive verify UI."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.engines.alarm import AlarmManager
from app.engines.browser_engine import BrowserPool
from app.engines.guard import classify_interruption
from app.engines.verification_engine import broadcast_event, subscribe_events, unsubscribe_events
from app.main import app


def test_classify_interruption_detects_login_otp_captcha_and_identity() -> None:
    assert classify_interruption("Verify it's you to continue", "YouTube Studio") == (
        "verification_required",
        "verify_identity",
    )
    assert classify_interruption("Please verify you are human", "Security") == (
        "verification_required",
        "captcha",
    )
    assert classify_interruption("Enter verification code sent to your phone", "2FA") == (
        "verification_required",
        "otp",
    )
    assert classify_interruption(
        "Sign in", "Google Accounts", url="https://accounts.google.com/v3/signin"
    ) == ("verification_required", "login")
    assert classify_interruption("Just a moment...", "Cloudflare") == ("waiting", "waiting")
    assert classify_interruption("Welcome to dashboard", "Home") == (None, None)


def test_browser_pool_park_get_and_pop() -> None:
    pool = BrowserPool()
    fake_ctx = SimpleNamespace()
    fake_page = SimpleNamespace()
    pool.park_page(
        "tok_test_1234567890",
        fake_ctx,  # type: ignore[arg-type]
        fake_page,  # type: ignore[arg-type]
        ttl_seconds=120,
        resume_state={"action": "interact", "remaining_steps": [{"type": "wait", "ms": 10}]},
    )
    got = pool.get_parked("tok_test_1234567890")
    assert got is not None
    assert got["context"] is fake_ctx
    assert got["resume_state"]["action"] == "interact"

    popped = pool.pop_parked("tok_test_1234567890")
    assert popped is not None
    assert pool.get_parked("tok_test_1234567890") is None


@pytest.mark.asyncio
async def test_verify_page_contains_interactive_controls_and_bottom_done() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/verify/AbCdEfGhIjKlMnOpQrStUvWx")
    assert resp.status_code == 200
    html = resp.text
    assert 'canvas id="view" width="1280" height="800"' in html
    assert "action: 'wheel'" in html
    assert "action: 'click'" in html
    assert "Done — Save &amp; Continue Backend" in html
    assert 'id="quick-text"' in html
    assert "user_active" in html


def test_alarm_manager_starts_and_stops_on_interaction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("USAPI_ALARM_ENABLED", "true")
    monkeypatch.setattr("app.engines.alarm._play_chime_once", lambda: None)

    mgr = AlarmManager()
    mgr.start("tok_alarm_1234567890", interval_seconds=0.05, max_duration_seconds=2.0)
    assert mgr.is_active("tok_alarm_1234567890") is True
    mgr.stop("tok_alarm_1234567890")
    assert mgr.is_active("tok_alarm_1234567890") is False


def test_verification_event_broadcast() -> None:
    q = subscribe_events()
    try:
        broadcast_event({"type": "verification_required", "token": "tok_ev_1234567890"})
        ev = q.get_nowait()
        assert ev["type"] == "verification_required"
        assert ev["token"] == "tok_ev_1234567890"
    finally:
        unsubscribe_events(q)
