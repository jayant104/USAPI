"""Tier 2: Persistent Playwright Browser Pool with concurrency cap, SSRF route guard, and isolated contexts."""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from playwright.async_api import Browser, BrowserContext, Page, Playwright, Route, async_playwright

from app.core.config import DATA_DIR, get_settings
from app.core.ssrf import validate_outbound_url


def build_storage_state(secret_bundle: dict[str, Any], base_url: str | None = None) -> dict[str, Any]:
    """Convert USAPI secret_bundle into Playwright storage_state format."""
    if isinstance(secret_bundle.get("storage_state"), dict):
        return secret_bundle["storage_state"]

    cookies = secret_bundle.get("cookies") or []
    normalized_cookies: list[dict[str, Any]] = []
    parsed_host = urlparse(base_url).hostname if base_url else None

    for c in cookies:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        item = {
            "name": str(c["name"]),
            "value": str(c.get("value", "")),
            "domain": str(c.get("domain") or parsed_host or "localhost"),
            "path": str(c.get("path") or "/"),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", False)),
            "sameSite": c.get("sameSite", "Lax") if c.get("sameSite") in ("Strict", "Lax", "None") else "Lax",
        }
        if isinstance(c.get("expires"), (int, float)):
            item["expires"] = float(c["expires"])
        normalized_cookies.append(item)

    origins: list[dict[str, Any]] = []
    local_storage = secret_bundle.get("local_storage") or {}
    if base_url and isinstance(local_storage, dict) and local_storage:
        parsed = urlparse(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        origins.append(
            {
                "origin": origin,
                "localStorage": [{"name": str(k), "value": str(v)} for k, v in local_storage.items()],
            }
        )

    return {"cookies": normalized_cookies, "origins": origins}


async def _ssrf_route_guard(route: Route) -> None:
    """Abort any Playwright network request targeting disallowed/internal URLs."""
    req_url = route.request.url
    if req_url.startswith(("about:", "data:", "blob:")):
        await route.continue_()
        return
    try:
        validate_outbound_url(req_url)
        await route.continue_()
    except HTTPException:
        await route.abort("blockedbyclient")


class BrowserPool:
    """Manages a shared Playwright Chromium instance with bounded, SSRF-guarded BrowserContexts."""

    def __init__(self) -> None:
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()
        self._sem: asyncio.Semaphore | None = None
        self._parked: dict[str, dict[str, Any]] = {}
        self._active_profiles: set[str] = set()

    def park_page(
        self,
        token: str,
        context: BrowserContext,
        page: Page,
        ttl_seconds: int = 300,
        resume_state: dict[str, Any] | None = None,
    ) -> None:
        """Keep a live BrowserContext + Page parked for human-in-the-loop verification."""
        self._parked[token] = {
            "context": context,
            "page": page,
            "expires_at": time.monotonic() + max(30, ttl_seconds),
            "resume_state": resume_state or {},
        }

    def get_parked(self, token: str) -> dict[str, Any] | None:
        """Return a non-expired parked page entry without removing it."""
        entry = self._parked.get(token)
        if not entry:
            return None
        if time.monotonic() > entry["expires_at"]:
            expired = self._parked.pop(token, None)
            if expired:
                asyncio.create_task(expired["context"].close())
            return None
        return entry

    def pop_parked(self, token: str) -> dict[str, Any] | None:
        """Remove and return a parked page entry."""
        return self._parked.pop(token, None)

    async def cleanup_expired_parked(self) -> None:
        """Close any parked contexts whose verification TTL has elapsed."""
        now = time.monotonic()
        expired_tokens = [tok for tok, entry in self._parked.items() if now > entry["expires_at"]]
        for tok in expired_tokens:
            entry = self._parked.pop(tok, None)
            if entry:
                try:
                    await entry["context"].close()
                except Exception:
                    pass

    def _get_sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, get_settings().max_browser_contexts))
        return self._sem

    async def _ensure_browser(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                self._playwright = await async_playwright().start()
                launch_args = ["--disable-blink-features=AutomationControlled"]
                try:
                    self._browser = await self._playwright.chromium.launch(
                        channel="chrome", headless=True, args=launch_args
                    )
                except Exception:
                    self._browser = await self._playwright.chromium.launch(headless=True, args=launch_args)
            return self._browser

    async def open_context(
        self,
        secret_bundle: dict[str, Any] | None = None,
        base_url: str | None = None,
        profile_key: str | None = None,
    ) -> BrowserContext:
        """Create a bounded, isolated, SSRF-guarded BrowserContext (with optional persistent disk profile)."""
        await self._get_sem().acquire()
        safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", profile_key) if profile_key else ""
        use_persistent = bool(safe_key) and safe_key not in self._active_profiles
        acquired_profile = ""
        try:
            default_ua = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
            ua = str(secret_bundle["user_agent"]) if secret_bundle and secret_bundle.get("user_agent") else default_ua
            storage_state = build_storage_state(secret_bundle, base_url=base_url) if secret_bundle else None

            if use_persistent:
                self._active_profiles.add(safe_key)
                acquired_profile = safe_key
                async with self._lock:
                    if self._playwright is None:
                        self._playwright = await async_playwright().start()
                profile_dir = DATA_DIR / "profiles" / safe_key
                profile_dir.mkdir(parents=True, exist_ok=True)
                launch_args = ["--disable-blink-features=AutomationControlled"]
                p_kwargs: dict[str, Any] = {
                    "viewport": {"width": 1280, "height": 800},
                    "user_agent": ua,
                    "headless": True,
                    "args": launch_args,
                }
                try:
                    context = await self._playwright.chromium.launch_persistent_context(
                        str(profile_dir), channel="chrome", **p_kwargs
                    )
                except Exception:
                    context = await self._playwright.chromium.launch_persistent_context(str(profile_dir), **p_kwargs)

                if storage_state and storage_state.get("cookies"):
                    try:
                        await context.add_cookies(storage_state["cookies"])
                    except Exception:
                        pass
            else:
                browser = await self._ensure_browser()
                kwargs: dict[str, Any] = {
                    "viewport": {"width": 1280, "height": 800},
                    "user_agent": ua,
                }
                if storage_state:
                    kwargs["storage_state"] = storage_state
                context = await browser.new_context(**kwargs)

            await context.add_init_script("Object.defineProperty(navigator, 'webdriver', { get: () => undefined });")
            await context.route("**/*", _ssrf_route_guard)

            orig_close = context.close

            async def _guarded_close() -> None:
                try:
                    await orig_close()
                finally:
                    if acquired_profile:
                        self._active_profiles.discard(acquired_profile)
                    self._get_sem().release()

            context.close = _guarded_close  # type: ignore[method-assign]
            return context
        except Exception:
            if acquired_profile:
                self._active_profiles.discard(acquired_profile)
            self._get_sem().release()
            raise

    async def inspect_page(
        self,
        url: str,
        secret_bundle: dict[str, Any] | None = None,
        base_url: str | None = None,
        wait_until: str = "domcontentloaded",
        profile_key: str | None = None,
    ) -> tuple[BrowserContext, Page]:
        """Validate URL against SSRF, open an isolated context, and navigate to URL."""
        validate_outbound_url(url)
        context = await self.open_context(
            secret_bundle=secret_bundle, base_url=base_url or url, profile_key=profile_key
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(url, wait_until=wait_until, timeout=25000)
            return context, page
        except Exception:
            await context.close()
            raise

    async def close(self) -> None:
        for tok in list(self._parked.keys()):
            entry = self._parked.pop(tok, None)
            if entry:
                try:
                    await entry["context"].close()
                except Exception:
                    pass
        async with self._lock:
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None


browser_pool = BrowserPool()
