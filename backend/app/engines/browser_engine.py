"""Tier 2: Persistent Playwright Browser Pool with concurrency cap, SSRF route guard, and isolated contexts."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException
from playwright.async_api import Browser, BrowserContext, Page, Playwright, Route, async_playwright

from app.core.config import get_settings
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

    def _get_sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, get_settings().max_browser_contexts))
        return self._sem

    async def _ensure_browser(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(headless=True)
            return self._browser

    async def open_context(
        self,
        secret_bundle: dict[str, Any] | None = None,
        base_url: str | None = None,
    ) -> BrowserContext:
        """Create a bounded, isolated, SSRF-guarded BrowserContext."""
        await self._get_sem().acquire()
        try:
            browser = await self._ensure_browser()
            kwargs: dict[str, Any] = {}
            if secret_bundle:
                kwargs["storage_state"] = build_storage_state(secret_bundle, base_url=base_url)
                if secret_bundle.get("user_agent"):
                    kwargs["user_agent"] = str(secret_bundle["user_agent"])
            context = await browser.new_context(**kwargs)
            await context.route("**/*", _ssrf_route_guard)

            orig_close = context.close

            async def _guarded_close() -> None:
                try:
                    await orig_close()
                finally:
                    self._get_sem().release()

            context.close = _guarded_close  # type: ignore[method-assign]
            return context
        except Exception:
            self._get_sem().release()
            raise

    async def inspect_page(
        self,
        url: str,
        secret_bundle: dict[str, Any] | None = None,
        base_url: str | None = None,
        wait_until: str = "domcontentloaded",
    ) -> tuple[BrowserContext, Page]:
        """Validate URL against SSRF, open an isolated context, and navigate to URL."""
        validate_outbound_url(url)
        context = await self.open_context(secret_bundle=secret_bundle, base_url=base_url or url)
        try:
            page = await context.new_page()
            await page.goto(url, wait_until=wait_until, timeout=25000)
            return context, page
        except Exception:
            await context.close()
            raise

    async def close(self) -> None:
        async with self._lock:
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None


browser_pool = BrowserPool()
