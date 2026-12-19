"""Independent background headless browser testing worker for authorized first-party elements."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext, Dialog, Page, Playwright, async_playwright

from app.core.config import DATA_DIR, get_settings

_THIRD_PARTY_AD_MARKERS = (
    "bicea.org",
    "adsterratech",
    "adsterra",
    "doubleclick",
    "googlesyndication",
    "googleadservices",
    "adnxs",
    "popads",
)


def _pid_is_alive(pid: int) -> bool:
    """Return True if a process with the given PID is currently running."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _build_worker_logger(log_path: Path) -> logging.Logger:
    """Create a private file logger for the background testing worker."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("usapi.testing_worker")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    resolved = str(log_path.resolve())
    if not any(isinstance(h, logging.FileHandler) and h.baseFilename == resolved for h in logger.handlers):
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    return logger


def is_authorized_first_party_candidate(
    page_url: str,
    href: str | None,
    inside_iframe: bool,
    element_id: str | None = None,
    element_class: str | None = None,
) -> bool:
    """Ensure only authorized first-party elements are tested and third-party ads are skipped."""
    if inside_iframe:
        return False

    combined = f"{href or ''} {element_id or ''} {element_class or ''}".lower()
    if any(marker in combined for marker in _THIRD_PARTY_AD_MARKERS):
        return False

    if not href or href.startswith(("#", "javascript:")):
        return True

    base_host = (urlparse(page_url).hostname or "").lower()
    target_host = (urlparse(href).hostname or "").lower()
    if not target_host:
        return True
    return target_host == base_host or target_host.endswith(f".{base_host}")


class BackgroundTestingWorker:
    """Runs an isolated, single-instance headless Chromium loop alongside USAPI."""

    def __init__(self, lock_file: Path | None = None) -> None:
        self._lock = asyncio.Lock()
        self._lock_file = lock_file or (DATA_DIR / "testing_worker.lock")
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._primary_page: Page | None = None
        self._owns_lock_file = False
        self._cycle_running = False

        # Runtime telemetry
        self.reload_count: int = 0
        self.elements_tested: int = 0
        self.tabs_closed: int = 0
        self.last_cycle_ms: float = 0.0
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done() and not self._stop_event.is_set()

    def _acquire_instance_lock(self) -> bool:
        """Prevent duplicate worker processes via an atomic PID lock file."""
        self._lock_file.parent.mkdir(parents=True, exist_ok=True)
        if self._lock_file.exists():
            try:
                existing_pid = int(self._lock_file.read_text(encoding="utf-8").strip() or "0")
            except ValueError:
                existing_pid = 0
            if existing_pid == os.getpid() or _pid_is_alive(existing_pid):
                return False
        self._lock_file.write_text(str(os.getpid()), encoding="utf-8")
        self._owns_lock_file = True
        return True

    def _release_instance_lock(self) -> None:
        if self._owns_lock_file and self._lock_file.exists():
            try:
                self._lock_file.unlink()
            except OSError:
                pass
        self._owns_lock_file = False

    async def start(self) -> bool:
        """Start the background browser testing worker if enabled and not already running."""
        async with self._lock:
            if self._task is not None and not self._task.done():
                return False

            settings = get_settings()
            logger = _build_worker_logger(Path(settings.testing_worker_log_file))
            if not settings.testing_worker_enabled:
                logger.info("Worker disabled by configuration; skipping startup.")
                return False

            target_url = settings.resolve_target_website_url()
            if not target_url:
                logger.info("TARGET_WEBSITE_URL is not configured; skipping worker startup.")
                return False

            if not self._acquire_instance_lock():
                logger.warning("Duplicate worker prevented (lock already held at %s).", self._lock_file)
                return False

            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop(target_url), name="usapi-testing-worker")
            logger.info("Worker startup initiated for target=%s", target_url)
            return True

    async def stop(self) -> None:
        """Gracefully stop the worker loop and close all isolated browser resources."""
        async with self._lock:
            settings = get_settings()
            logger = _build_worker_logger(Path(settings.testing_worker_log_file))
            self._stop_event.set()
            if self._task is not None:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
                self._task = None
            await self._close_browser()
            self._release_instance_lock()
            logger.info(
                "Worker shutdown complete (reloads=%d, elements=%d, tabs_closed=%d).",
                self.reload_count,
                self.elements_tested,
                self.tabs_closed,
            )

    async def _launch_browser(self) -> None:
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        self._context = await self._browser.new_context(viewport={"width": 1280, "height": 720})
        self._primary_page = await self._context.new_page()
        self._primary_page.set_default_timeout(5000)
        self._attach_tab_guards(self._context, self._primary_page)

    def _attach_tab_guards(self, context: BrowserContext, primary: Page) -> None:
        """Immediately close any secondary tabs or popups while preserving the primary tab."""

        async def _close_secondary(page: Page) -> None:
            if page is primary:
                return
            try:
                if not page.is_closed():
                    await page.close()
                    self.tabs_closed += 1
                    settings = get_settings()
                    _build_worker_logger(Path(settings.testing_worker_log_file)).info(
                        "Closed secondary test tab (total_closed=%d).", self.tabs_closed
                    )
            except Exception:
                pass

        def _on_page(page: Page) -> None:
            if page is not primary:
                asyncio.create_task(_close_secondary(page))

        def _on_dialog(dialog: Dialog) -> None:
            asyncio.create_task(dialog.dismiss())

        context.on("page", _on_page)
        primary.on("popup", _on_page)
        primary.on("dialog", _on_dialog)

    async def _close_browser(self) -> None:
        for resource in (self._primary_page, self._context, self._browser):
            if resource is not None:
                try:
                    await resource.close()
                except Exception:
                    pass
        self._primary_page = None
        self._context = None
        self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def _run_loop(self, target_url: str) -> None:
        settings = get_settings()
        logger = _build_worker_logger(Path(settings.testing_worker_log_file))
        try:
            await self._launch_browser()
            assert self._primary_page is not None
            await self._primary_page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            logger.info("Website loaded in headless Chromium: %s", target_url)

            while not self._stop_event.is_set():
                if self._cycle_running:
                    await asyncio.sleep(0.05)
                    continue

                self._cycle_running = True
                cycle_start = time.perf_counter()
                try:
                    await self.run_single_cycle(target_url)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_error = str(exc)
                    logger.error("Cycle error (%s); attempting recovery.", exc)
                    await self._recover_browser(target_url, logger)
                finally:
                    self.last_cycle_ms = round((time.perf_counter() - cycle_start) * 1000.0, 2)
                    self._cycle_running = False
                    logger.info(
                        "Cycle complete (duration_ms=%.2f, reloads=%d, elements=%d, tabs_closed=%d).",
                        self.last_cycle_ms,
                        self.reload_count,
                        self.elements_tested,
                        self.tabs_closed,
                    )

                remaining_s = max(0.05, (settings.testing_worker_cycle_ms - self.last_cycle_ms) / 1000.0)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=remaining_s)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        finally:
            await self._close_browser()

    async def _recover_browser(self, target_url: str, logger: logging.Logger) -> None:
        if self._stop_event.is_set():
            return
        await self._close_browser()
        await self._launch_browser()
        if self._primary_page is not None:
            await self._primary_page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            logger.info("Browser recovered and reloaded %s.", target_url)

    async def run_single_cycle(self, target_url: str) -> dict[str, Any]:
        """Run one non-overlapping test pass on authorized first-party test elements."""
        settings = get_settings()
        logger = _build_worker_logger(Path(settings.testing_worker_log_file))
        page = self._primary_page
        context = self._context
        if page is None or context is None or page.is_closed():
            await self._recover_browser(target_url, logger)
            page = self._primary_page
            context = self._context
        assert page is not None and context is not None

        if not page.url or page.url == "about:blank":
            await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)

        selectors = settings.testing_worker_selectors
        candidates: list[dict[str, Any]] = await page.evaluate(
            """(sel) => {
                const nodes = Array.from(document.querySelectorAll(sel));
                return nodes.map((el, idx) => ({
                    index: idx,
                    href: el.getAttribute('href') || '',
                    id: el.id || '',
                    className: typeof el.className === 'string' ? el.className : '',
                    insideIframe: window.self !== window.top
                }));
            }""",
            selectors,
        )

        processed_this_cycle = 0
        for item in candidates:
            if self._stop_event.is_set():
                break
            if not is_authorized_first_party_candidate(
                page.url,
                item.get("href"),
                bool(item.get("insideIframe")),
                item.get("id"),
                item.get("className"),
            ):
                continue

            locator = page.locator(selectors).nth(item["index"])
            if await locator.is_visible():
                await locator.click(timeout=1500)
                processed_this_cycle += 1
                self.elements_tested += 1
                await self._close_extra_tabs(context, page, logger)

        if processed_this_cycle > 0 and page.url != target_url:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
            self.reload_count += 1
        elif processed_this_cycle > 0:
            await page.reload(wait_until="domcontentloaded", timeout=15000)
            self.reload_count += 1
        elif settings.testing_worker_reload_every_cycle:
            if await self._page_has_third_party_ads(page):
                logger.info("Continuous reload skipped: third-party ad scripts detected on page.")
            else:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
                self.reload_count += 1

        logger.info("Test elements processed in cycle: %d", processed_this_cycle)
        return {
            "processed": processed_this_cycle,
            "reloads": self.reload_count,
            "tabs_closed": self.tabs_closed,
        }

    async def _page_has_third_party_ads(self, page: Page) -> bool:
        """Return True if the current DOM contains known third-party ad scripts or iframes."""
        urls: list[str] = await page.evaluate(
            """() => {
                const items = [];
                for (const s of document.querySelectorAll('script[src]')) items.push(s.src || '');
                for (const f of document.querySelectorAll('iframe[src]')) items.push(f.src || '');
                return items;
            }"""
        )
        joined = " ".join(urls).lower()
        return any(marker in joined for marker in _THIRD_PARTY_AD_MARKERS)

    async def _close_extra_tabs(
        self, context: BrowserContext, primary: Page, logger: logging.Logger
    ) -> None:
        for extra in list(context.pages):
            if extra is not primary and not extra.is_closed():
                try:
                    await extra.close()
                    self.tabs_closed += 1
                    logger.info("Closed extra test tab (total_closed=%d).", self.tabs_closed)
                except Exception:
                    pass


testing_worker = BackgroundTestingWorker()
