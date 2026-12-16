"""Tests for 3-Layer Universal Interruption Analyzer, parked page handoff, and live verify UI."""

from __future__ import annotations

from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import DATA_DIR
from app.engines.alarm import AlarmManager
from app.engines.browser_engine import BrowserPool, browser_pool
from app.engines.guard import (
    NetworkChallengeTracker,
    classify_http_challenge,
    classify_interruption,
    inspect_page_interruption,
)
from app.engines.http_engine import FastHttpEngine, classify_response
from app.engines.inspector_engine import extract_semantic_map
from app.engines.verification_engine import broadcast_event, subscribe_events, unsubscribe_events
from app.engines.web_engine import upload_and_get_links
from app.main import app


def test_classify_interruption_universal_providers() -> None:
    assert classify_interruption("Verify it's you to continue", "YouTube Studio") == (
        "verification_required",
        "verify_identity",
    )
    assert classify_interruption("Please verify you are human", "Security") == (
        "verification_required",
        "captcha",
    )
    assert classify_interruption("Enter the characters you see below", "Amazon") == (
        "verification_required",
        "captcha",
    )
    assert classify_interruption("Slide to verify", "DataDome") == (
        "verification_required",
        "captcha",
    )
    assert classify_interruption(
        "Challenge", "Check", url="https://challenges.cloudflare.com/turnstile/v0"
    ) == ("verification_required", "captcha")
    assert classify_interruption("Enter 6-digit code from authenticator app", "2FA") == (
        "verification_required",
        "otp",
    )
    assert classify_interruption(
        "Sign in", "Google Accounts", url="https://accounts.google.com/v3/signin"
    ) == ("verification_required", "login")
    assert classify_interruption("Just a moment...", "Cloudflare") == ("waiting", "waiting")
    assert classify_interruption("Welcome to dashboard", "Home") == (None, None)


def test_network_challenge_tracker_layer1() -> None:
    t1 = NetworkChallengeTracker()
    t1.record(403, "https://example.com/api", {"cf-mitigated": "challenge"})
    assert (t1.detected_status, t1.detected_kind) == ("verification_required", "captcha")

    t2 = NetworkChallengeTracker()
    t2.record(200, "https://example.com/auth", {"content-type": "application/json"}, {"otp_required": True})
    assert (t2.detected_status, t2.detected_kind) == ("verification_required", "otp")

    t3 = NetworkChallengeTracker()
    t3.record(403, "https://example.com/checkpoint/verify", {})
    assert (t3.detected_status, t3.detected_kind) == ("verification_required", "verify_identity")


def test_http_challenge_classifier_layer3() -> None:
    assert classify_http_challenge(403, "Protected", headers={"x-datadome": "protected"}) == "verification_required"
    assert classify_http_challenge(401, "Unauthorized") == "auth_expired"
    assert classify_http_challenge(200, "<html><body>Enter the characters you see below</body></html>") == "verification_required"
    assert classify_http_challenge(200, "<html><body>Normal product page</body></html>") == "ok"
    assert classify_response(503, "Checking your browser... cf-turnstile") == "verification_required"


@pytest.mark.asyncio
async def test_live_browser_nested_iframe_and_semantic_signals() -> None:
    context = await browser_pool.open_context()
    try:
        page = await context.new_page()
        await page.set_content(
            """
            <html>
              <body>
                <h1>Checkout</h1>
                <div role="dialog" aria-modal="true">Security Check Required</div>
                <iframe srcdoc='<form><input autocomplete="one-time-code" name="otp" placeholder="OTP" /></form>'></iframe>
              </body>
            </html>
            """
        )
        status, kind = await inspect_page_interruption(page)
        assert status == "verification_required"
        assert kind in ("verify_identity", "otp")

        smap = await extract_semantic_map(page)
        assert smap["signals"]["has_dialogs"] is True
        assert len(smap["active_dialogs"]) == 1
    finally:
        await context.close()
        await browser_pool.close()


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


@pytest.mark.asyncio
async def test_persistent_profile_and_upload_resume(tmp_path: Path) -> None:
    pkey = "ses_pytest_persist_check"
    pdir = DATA_DIR / "profiles" / pkey
    if pdir.exists():
        shutil.rmtree(pdir, ignore_errors=True)

    sample = tmp_path / "hello.txt"
    sample.write_text("usapi upload resume test", encoding="utf-8")

    context = await browser_pool.open_context(profile_key=pkey)
    try:
        assert pdir.exists()
        page = context.pages[0] if context.pages else await context.new_page()
        await page.set_content(
            """
            <html><body>
              <input id="f" type="file" />
              <button id="go" type="button" onclick="document.getElementById('out').href='https://example.com/ok/123'; document.getElementById('out').textContent='https://example.com/ok/123';">Submit</button>
              <a id="out" href=""></a>
            </body></html>
            """
        )
        res = await upload_and_get_links(
            url="https://example.com/upload",
            file_path=str(sample),
            submit_selector="#go",
            wait_ms=1500,
            resume_existing=(context, page),
        )
        assert res["success"] is True
        assert res["primary_link"] == "https://example.com/ok/123"
    finally:
        await browser_pool.close()
        shutil.rmtree(pdir, ignore_errors=True)


@pytest.mark.asyncio
async def test_http_engine_reuses_pooled_session_per_loop() -> None:
    eng = FastHttpEngine()
    s1 = eng._get_session()
    s2 = eng._get_session()
    assert s1 is s2
    await eng.close()
    assert len(eng._sessions) == 0
