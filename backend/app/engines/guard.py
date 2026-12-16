"""Self-Healing Execution Guard: detects CAPTCHAs/waitlists and dismisses popups/ads."""

from __future__ import annotations

from playwright.async_api import Page

_LOGIN_URL_MARKERS = (
    "accounts.google.com",
    "accounts.youtube.com",
    "/signin",
    "/login",
    "/checkpoint",
    "/challenge",
)

_CAPTCHA_MARKERS = (
    "verify you are human",
    "i'm not a robot",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
)

_OTP_MARKERS = (
    "enter verification code",
    "one-time password",
    "two-factor authentication",
    "2-step verification",
    "enter the code",
)

_IDENTITY_MARKERS = (
    "verify it's you",
    "security check",
    "confirm it's you",
)

_LOGIN_TEXT_MARKERS = (
    "sign in to continue",
    "enter your password",
    "forgot password",
    "use your google account",
)

_VERIFICATION_MARKERS = (
    *_IDENTITY_MARKERS,
    *_CAPTCHA_MARKERS,
    *_OTP_MARKERS,
    *_LOGIN_TEXT_MARKERS,
)

_WAITING_MARKERS = (
    "checking your browser",
    "just a moment",
    "you are in line",
    "please wait while we verify",
    "security waitlist",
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


def classify_interruption(page_text: str, title: str = "", url: str = "") -> tuple[str | None, str | None]:
    """Classify runtime page interruptions into (status, kind)."""
    combined = f"{title}\n{page_text}".lower()
    low_url = (url or "").lower()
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


async def inspect_page_interruption(page: Page) -> tuple[str | None, str | None]:
    """Fast live-DOM + text + URL check for CAPTCHA, OTP, 2FA, Verify it's you, or Login walls."""
    try:
        title = await page.title()
    except Exception:
        title = ""
    try:
        body_txt = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 4000) : ''")
    except Exception:
        body_txt = ""

    status, kind = classify_interruption(body_txt, title=title, url=page.url)
    if status == "verification_required":
        return status, kind

    # Fast DOM selector checks for visual challenges without text
    dom_checks = (
        ('ytcp-auth-confirmation-dialog, [role="dialog"]:has-text("Verify it\'s you")', "verify_identity"),
        ('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha, .cf-turnstile', "captcha"),
        ('input[autocomplete="one-time-code"], input[name*="otp" i], input[id*="otp" i]', "otp"),
        ('input[type="password"]', "login"),
    )
    for selector, dom_kind in dom_checks:
        try:
            loc = page.locator(selector)
            if await loc.count() > 0 and await loc.first.is_visible():
                return "verification_required", dom_kind
        except Exception:
            continue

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
