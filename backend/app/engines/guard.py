"""3-Layer Universal Interruption Analyzer & Self-Healing Execution Guard.

Layer 1: Network response & header watcher (401/403/429/503 WAF headers, challenge URLs/JSON).
Layer 2: Multi-frame DOM, iframe, provider, and text/URL classification across all frames.
Layer 3: Shared HTTP challenge classification + popup/banner dismissal.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

_LOGIN_URL_MARKERS = (
    "accounts.google.com",
    "accounts.youtube.com",
    "login.microsoftonline.com",
    "login.live.com",
    "/signin",
    "/login",
    "/checkpoint",
    "/challenge",
    "/oauth/authorize",
)

_IGNORED_BG_FRAME_MARKERS = (
    "rotatecookiespage",
    "persist_identity",
    "checkconnection",
    "listaccounts",
    "passive=true",
)

_CHALLENGE_PROVIDER_URL_MARKERS = (
    "challenges.cloudflare.com",
    "cdn-cgi/challenge-platform",
    "geo.captcha-delivery.com",
    "arkoselabs.com",
    "funcaptcha.com",
    "captcha.awswaf.com",
    "captcha.px-cdn.net",
    "perimeterx.net",
    "recaptcha/api2",
    "recaptcha/enterprise",
    "hcaptcha.com/1/",
    "geetest.com",
)

_CAPTCHA_MARKERS = (
    "verify you are human",
    "please verify you are a human",
    "i'm not a robot",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "challenges.cloudflare.com",
    "geo.captcha-delivery.com",
    "arkoselabs",
    "funcaptcha",
    "px-captcha",
    "geetest",
    "captchacharacters",
    "enter the characters you see below",
    "type the characters you see",
    "slide to verify",
    "press & hold",
    "press and hold",
    "unusual traffic from your computer",
    "automated access to amazon data",
)

_OTP_MARKERS = (
    "enter verification code",
    "one-time password",
    "two-factor authentication",
    "2-step verification",
    "enter the code",
    "enter 6-digit code",
    "authenticator app",
    "verification code sent",
)

_IDENTITY_MARKERS = (
    "verify it's you",
    "security check",
    "confirm it's you",
    "confirm your identity",
    "verify your account",
    "match the number",
)

_LOGIN_TEXT_MARKERS = (
    "sign in to continue",
    "log in to continue",
    "enter your password",
    "forgot password",
    "use your google account",
    "sign in to your account",
)

_WAITING_MARKERS = (
    "checking your browser",
    "just a moment",
    "you are in line",
    "please wait while we verify",
    "security waitlist",
    "checking if the site connection is secure",
)

_DISMISS_SELECTORS = (
    'button[aria-label="Close"]',
    'button[aria-label="Dismiss"]',
    ".ytp-ad-skip-button",
    'button:has-text("Skip")',
    'button:has-text("Not now")',
    'button:has-text("No thanks")',
    'button:has-text("Got it")',
    'button:has-text("Accept all")',
    'button:has-text("Close")',
)

# High-confidence DOM selectors scanned across main page AND nested iframes.
_FRAME_DOM_CHECKS: tuple[tuple[str, str], ...] = (
    ('ytcp-auth-confirmation-dialog, [role="dialog"]:has-text("Verify it\'s you")', "verify_identity"),
    (
        'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"], '
        'iframe[src*="cdn-cgi/challenge-platform"], iframe[src*="geo.captcha-delivery.com"], '
        'iframe[src*="arkoselabs.com"], iframe[src*="funcaptcha.com"], iframe[src*="captcha.awswaf.com"], '
        'iframe[src*="perimeterx.net"], iframe[src*="captcha.px-cdn.net"], '
        '.g-recaptcha, .h-captcha, .cf-turnstile, #datadome, div[id^="datadome"], '
        '#arkoseFrame, .arkose-modal, #funcaptcha, .geetest_wind, .geetest_panel, .geetest_holder, '
        '#px-captcha, .px-captcha-container, input#captchacharacters, input[name="cf-turnstile-response"]',
        "captcha",
    ),
    (
        'input[autocomplete="one-time-code"], input[name*="otp" i], input[id*="otp" i], '
        'input[name*="totp" i], input[name*="2fa" i], input[name*="mfa" i]',
        "otp",
    ),
    ('input[type="password"]', "login"),
)


def classify_interruption(page_text: str, title: str = "", url: str = "") -> tuple[str | None, str | None]:
    """Classify runtime page interruptions into (status, kind)."""
    combined = f"{title}\n{page_text}".lower()
    low_url = (url or "").lower()

    if any(m in low_url for m in _CHALLENGE_PROVIDER_URL_MARKERS):
        return "verification_required", "captcha"
    if any(m in combined for m in _IDENTITY_MARKERS):
        return "verification_required", "verify_identity"
    if any(m in combined for m in _CAPTCHA_MARKERS):
        return "verification_required", "captcha"
    if any(m in combined for m in _OTP_MARKERS):
        return "verification_required", "otp"
    if any(m in low_url for m in _LOGIN_URL_MARKERS) or any(m in combined for m in _LOGIN_TEXT_MARKERS):
        return "verification_required", "login"
    if any(marker in combined for marker in _WAITING_MARKERS):
        return "waiting", "waiting"
    return None, None


def detect_interruption(page_text: str, title: str = "") -> str | None:
    """Classify runtime page interruptions into verification_required or waiting."""
    status, _ = classify_interruption(page_text, title=title)
    return status


def classify_http_challenge(
    status_code: int,
    body_text: str,
    url: str = "",
    headers: dict[str, str] | None = None,
) -> str:
    """Shared HTTP-layer classification covering 401/403, WAF 429/503, and 200 soft-blocks."""
    lower_headers = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    lower_body = (body_text or "")[:12000].lower()

    # Provider challenge headers (Cloudflare, DataDome, AWS WAF, PerimeterX)
    if lower_headers.get("cf-mitigated") == "challenge":
        return "verification_required"
    if "x-datadome" in lower_headers or "x-px-block" in lower_headers:
        return "verification_required"
    if "captcha" in lower_headers.get("x-amzn-waf-action", ""):
        return "verification_required"

    if status_code in (401, 403):
        if any(m in lower_body for m in ("captcha", "verify", "challenge", "turnstile", "mfa", "otp", "datadome", "arkose")):
            return "verification_required"
        return "auth_expired"

    if status_code in (429, 503):
        status, _ = classify_interruption(lower_body, url=url)
        if status == "verification_required":
            return "verification_required"
        if status_code == 429:
            return "rate_limited"
        return "error"

    if 200 <= status_code < 400:
        status, _ = classify_interruption(lower_body, url=url)
        if status == "verification_required":
            return "verification_required"
        return "ok"

    return "error"


@dataclass
class NetworkChallengeTracker:
    """Layer 1 watcher capturing challenge/login responses emitted during page execution."""

    detected_status: str | None = None
    detected_kind: str | None = None
    evidence_url: str | None = None
    seen_statuses: list[int] = field(default_factory=list)

    def record(self, status: int, url: str, headers: dict[str, str], json_data: dict[str, Any] | None = None) -> None:
        self.seen_statuses.append(status)
        if self.detected_status == "verification_required":
            return

        low_url = (url or "").lower()
        low_headers = {str(k).lower(): str(v).lower() for k, v in headers.items()}

        if low_headers.get("cf-mitigated") == "challenge" or "x-datadome" in low_headers or "x-px-block" in low_headers:
            self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "captcha", url
            return
        if "captcha" in low_headers.get("x-amzn-waf-action", ""):
            self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "captcha", url
            return

        if any(m in low_url for m in _CHALLENGE_PROVIDER_URL_MARKERS):
            self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "captcha", url
            return

        if json_data:
            flat = json.dumps(json_data).lower()
            if any(k in flat for k in ("verification_required", "challenge_url", "checkpoint_url", "captcha_required")):
                self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "captcha", url
                return
            if any(k in flat for k in ("otp_required", "mfa_required", "two_factor")):
                self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "otp", url
                return

        if status in (401, 403) and any(m in low_url for m in ("/checkpoint", "/challenge", "/auth", "/verify")):
            self.detected_status, self.detected_kind, self.evidence_url = "verification_required", "verify_identity", url


def attach_network_watcher(page: Page) -> NetworkChallengeTracker:
    """Attach a non-blocking Layer-1 network response watcher to a Playwright Page."""
    tracker = NetworkChallengeTracker()

    async def _inspect_response(resp: Any) -> None:
        try:
            url = str(resp.url)
            status = int(resp.status)
            headers = dict(resp.headers)
            json_data = None
            ctype = str(headers.get("content-type", "")).lower()
            if "application/json" in ctype and status in (200, 401, 403, 429):
                raw = await resp.text()
                if len(raw) < 16384:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        json_data = parsed
            tracker.record(status, url, headers, json_data=json_data)
        except Exception:
            pass

    page.on("response", lambda resp: asyncio.create_task(_inspect_response(resp)))
    return tracker


async def inspect_page_interruption(
    page: Page,
    tracker: NetworkChallengeTracker | None = None,
) -> tuple[str | None, str | None]:
    """3-Layer check across network tracker, all frames, DOM selectors, text, and URL."""
    try:
        title = await page.title()
    except Exception:
        title = ""
    try:
        body_txt = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 5000) : ''")
    except Exception:
        body_txt = ""

    status, kind = classify_interruption(body_txt, title=title, url=page.url)
    if status == "verification_required":
        return status, kind

    # Layer 2a: Scan nested iframes' URLs and text
    for frame in page.frames:
        try:
            f_url = (frame.url or "").lower()
            if any(bg in f_url for bg in _IGNORED_BG_FRAME_MARKERS):
                continue
            if any(m in f_url for m in _CHALLENGE_PROVIDER_URL_MARKERS):
                return "verification_required", "captcha"
            if frame != page.main_frame:
                if any(m in f_url for m in _LOGIN_URL_MARKERS):
                    # Only treat a sub-frame login URL as a wall if it is visibly rendered with an input.
                    has_vis = await frame.locator('input[type="password"], input[type="email"]').count() > 0
                    if has_vis:
                        return "verification_required", "login"
                ftxt = await frame.evaluate("() => document.body ? document.body.innerText.slice(0, 1500) : ''")
                f_status, f_kind = classify_interruption(ftxt, url=f_url)
                if f_status == "verification_required":
                    return f_status, f_kind
        except Exception:
            continue

    # Layer 2b: Scan DOM selectors across main frame and every sub-frame
    for target_frame in page.frames:
        for selector, dom_kind in _FRAME_DOM_CHECKS:
            try:
                loc = target_frame.locator(selector)
                if await loc.count() > 0 and await loc.first.is_visible():
                    return "verification_required", dom_kind
            except Exception:
                continue

    # Layer 1: Check NetworkChallengeTracker if no DOM match already won
    if tracker is not None and tracker.detected_status == "verification_required":
        return tracker.detected_status, tracker.detected_kind

    return status, kind


async def dismiss_popups(page: Page) -> int:
    """Attempt to dismiss common modals, cookie banners, or skippable ad overlays."""
    dismissed = 0
    for sel in _DISMISS_SELECTORS:
        try:
            loc = page.locator(sel)
            if await loc.count() > 0 and await loc.first.is_visible():
                await loc.first.click(timeout=800)
                dismissed += 1
                await page.wait_for_timeout(300)
        except Exception:
            continue
    if dismissed == 0:
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass
    return dismissed
