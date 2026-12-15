"""Self-Healing Execution Guard: detects CAPTCHAs/waitlists and dismisses popups/ads."""

from __future__ import annotations

from playwright.async_api import Page

_VERIFICATION_MARKERS = (
    "verify it's you",
    "verify you are human",
    "i'm not a robot",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "enter verification code",
    "one-time password",
    "two-factor authentication",
    "2-step verification",
    "security check",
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


def detect_interruption(page_text: str, title: str = "") -> str | None:
    """Classify runtime page interruptions into verification_required or waiting."""
    combined = f"{title}\n{page_text}".lower()
    if any(marker in combined for marker in _VERIFICATION_MARKERS):
        return "verification_required"
    if any(marker in combined for marker in _WAITING_MARKERS):
        return "waiting"
    return None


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
