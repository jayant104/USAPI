from __future__ import annotations

import asyncio
import ctypes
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
    """Return True if a process with the given PID is currently running (Windows + POSIX)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            process_query_limited = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                return False
            exit_code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            ctypes.windll.kernel32.CloseHandle(handle)
            return exit_code.value == 259  # STILL_ACTIVE
        except Exception:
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


def _urls_differ(current_url: str, target_url: str) -> bool:
    """Return True if the browser moved away from the target website URL."""
    if not current_url or not target_url:
        return False
    cur = urlparse(current_url)
    tgt = urlparse(target_url)
    cur_host = (cur.hostname or "").lower().removeprefix("www.")
    tgt_host = (tgt.hostname or "").lower().removeprefix("www.")
    cur_path = cur.path.rstrip("/")
    tgt_path = tgt.path.rstrip("/")
    return cur_host != tgt_host or cur_path != tgt_path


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
    """Check if an element is an authorized first-party candidate (used when click_all=False)."""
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
    """Runs an isolated, single-instance headless Chromium sequential click & reload loop alongside USAPI."""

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
        self.redirects_recovered: int = 0
        self.last_cycle_ms: float = 0.0
        self.last_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done() and not self._stop_event.is_set()

    def _acquire_instance_lock(self) -> bool:
        """Prevent duplicate worker processes via a PID lock file."""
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
            logger.info("Worker startup initiated for target=%s (click_all=%s)", target_url, settings.testing_worker_click_all)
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
                "Worker shutdown complete (reloads=%d, elements=%d, tabs_closed=%d, redirects=%d).",
                self.reload_count,
                self.elements_tested,
                self.tabs_closed,
                self.redirects_recovered,
            )

    async def _launch_browser(self) -> None:
        settings = get_settings()
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=settings.testing_worker_headless,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        self._context = await self._browser.new_context(viewport={"width": 1366, "height": 768})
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
                        "Closed newly opened tab/popup immediately (total_closed=%d).", self.tabs_closed
                    )
            except Exception:
                pass
            try:
                if not primary.is_closed():
                    await primary.bring_to_front()
            except Exception:
                pass

        def _on_page(page: Page) -> None:
            if page is not primary:
                asyncio.create_task(_close_secondary(page))

        def _on_dialog(dialog: Dialog) -> None:
            asyncio.create_task(self._dismiss_dialog(dialog))

        context.on("page", _on_page)
        primary.on("popup", _on_page)
        primary.on("dialog", _on_dialog)

    async def _dismiss_dialog(self, dialog: Dialog) -> None:
        try:
            await dialog.dismiss()
        except Exception:
            pass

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
            await self._primary_page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.5)
            if self._context is not None:
                await self._close_extra_tabs(self._context, self._primary_page, logger)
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
                        "Cycle complete (duration_ms=%.2f, reloads=%d, elements=%d, tabs_closed=%d, redirects=%d).",
                        self.last_cycle_ms,
                        self.reload_count,
                        self.elements_tested,
                        self.tabs_closed,
                        self.redirects_recovered,
                    )

                remaining_s = max(0.1, (settings.testing_worker_cycle_ms - self.last_cycle_ms) / 1000.0)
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
        await asyncio.sleep(0.8)
        await self._launch_browser()
        if self._primary_page is not None:
            await self._primary_page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(1.0)
            logger.info("Browser recovered and reloaded %s.", target_url)

    async def _discover_and_tag_items(
        self, page: Page, selectors: str, click_all: bool, max_items: int
    ) -> list[dict[str, Any]]:
        """Tag all visible clickable items (buttons, links, popups, clickable content, iframes) in strict order."""
        items: list[dict[str, Any]] = await page.evaluate(
            """({ selectors, clickAll, maxItems }) => {
                document.querySelectorAll('[data-usapi-idx]').forEach(el => {
                    el.removeAttribute('data-usapi-idx');
                });

                const seen = new Set();
                const rawCandidates = [];

                const isVisibleBox = (el) => {
                    const style = window.getComputedStyle(el);
                    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) {
                        return false;
                    }
                    const rect = el.getBoundingClientRect();
                    return rect.width >= 8 && rect.height >= 8;
                };

                const pushCandidate = (el, insideIframe = false) => {
                    if (!el || seen.has(el)) return;
                    if (!isVisibleBox(el)) return;
                    seen.add(el);
                    rawCandidates.push({ el, insideIframe });
                };

                // 1. Standard buttons, links, popup buttons, onclick elements
                try {
                    document.querySelectorAll(selectors).forEach(el => pushCandidate(el, false));
                } catch (e) {}

                // 2. Clickable content cards, popup overlays, and visible iframes when clickAll is enabled
                if (clickAll) {
                    document.querySelectorAll('iframe, div, span, section, article, img, li').forEach(el => {
                        const tag = el.tagName.toLowerCase();
                        if (tag === 'iframe') {
                            pushCandidate(el, true);
                            return;
                        }
                        const style = window.getComputedStyle(el);
                        if (style && style.cursor === 'pointer') {
                            // Avoid picking a giant container that wraps already-selected buttons
                            const hasInteractiveChild = el.querySelector('button, a[href], [role="button"], input[type="button"], input[type="submit"]');
                            if (!hasInteractiveChild) {
                                pushCandidate(el, false);
                            }
                        }
                    });
                }

                // Deduplicate identical/overlapping click boxes and assign sequential data-usapi-idx
                const results = [];
                const boxSet = new Set();
                for (const item of rawCandidates) {
                    if (results.length >= maxItems) break;
                    const el = item.el;
                    const r = el.getBoundingClientRect();
                    const key = `${Math.round(r.left / 10)}_${Math.round(r.top / 10)}_${Math.round(r.width / 10)}_${Math.round(r.height / 10)}`;
                    if (boxSet.has(key)) continue;
                    boxSet.add(key);

                    const idx = results.length;
                    el.setAttribute('data-usapi-idx', String(idx));
                    results.push({
                        index: idx,
                        tag: el.tagName.toLowerCase(),
                        text: (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim().slice(0, 40),
                        href: el.getAttribute('href') || '',
                        id: el.id || '',
                        className: typeof el.className === 'string' ? el.className : '',
                        insideIframe: item.insideIframe || (window.self !== window.top),
                    });
                }
                return results;
            }""",
            {"selectors": selectors, "clickAll": click_all, "maxItems": max_items},
        )
        return items

    async def _click_tagged_item(self, page: Page, idx: int) -> bool:
        """Scroll the tagged element into view and click its screen coordinates (works on buttons, popups, content, iframes)."""
        coords: dict[str, Any] | None = await page.evaluate(
            """(idx) => {
                const el = document.querySelector(`[data-usapi-idx="${idx}"]`);
                if (!el) return null;
                el.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'center' });
                const r = el.getBoundingClientRect();
                if (r.width < 2 || r.height < 2) return null;
                return {
                    x: Math.max(1, Math.min(window.innerWidth - 2, r.left + r.width / 2)),
                    y: Math.max(1, Math.min(window.innerHeight - 2, r.top + r.height / 2)),
                };
            }""",
            idx,
        )
        if not coords:
            return False

        await asyncio.sleep(0.08)
        await page.mouse.click(coords["x"], coords["y"])
        return True

    async def _cleanup_after_click(
        self,
        context: BrowserContext,
        page: Page,
        target_url: str,
        click_delay_ms: int,
        logger: logging.Logger,
    ) -> bool:
        """Immediately remove newly opened tabs/popups and bounce back if the main tab redirected."""
        await asyncio.sleep(max(0.15, click_delay_ms / 1000.0))

        # 1. Close any extra tab or popup window opened by the click
        await self._close_extra_tabs(context, page, logger)

        if page.is_closed():
            await self._recover_browser(target_url, logger)
            return True

        try:
            await page.bring_to_front()
        except Exception:
            pass

        # 2. If the click redirected the primary tab away, immediately return to TARGET_WEBSITE_URL
        if _urls_differ(page.url, target_url):
            self.redirects_recovered += 1
            logger.info("Same-tab redirect detected (%s) -> returning to %s", page.url, target_url)
            await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(0.8)
            await self._close_extra_tabs(context, page, logger)
            return True

        # 3. Dismiss any spawned modal overlay
        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass

        return False

    async def run_single_cycle(self, target_url: str) -> dict[str, Any]:
        """Run 1 full sequential pass over all clickable items, then reload the page."""
        settings = get_settings()
        logger = _build_worker_logger(Path(settings.testing_worker_log_file))
        page = self._primary_page
        context = self._context
        if page is None or context is None or page.is_closed():
            await self._recover_browser(target_url, logger)
            page = self._primary_page
            context = self._context
        assert page is not None and context is not None

        if not page.url or page.url == "about:blank" or _urls_differ(page.url, target_url):
            await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(0.8)
            await self._close_extra_tabs(context, page, logger)

        candidates = await self._discover_and_tag_items(
            page,
            settings.testing_worker_selectors,
            settings.testing_worker_click_all,
            settings.testing_worker_max_items,
        )
        total_discovered = len(candidates)
        logger.info("Pass started: discovered %d clickable items on %s", total_discovered, target_url)

        processed_this_cycle = 0
        for item in candidates:
            if self._stop_event.is_set():
                break

            if not settings.testing_worker_click_all and not is_authorized_first_party_candidate(
                page.url,
                item.get("href"),
                bool(item.get("insideIframe")),
                item.get("id"),
                item.get("className"),
            ):
                continue

            idx = int(item["index"])
            try:
                clicked = await self._click_tagged_item(page, idx)
            except Exception as exc:
                logger.warning("Click failed on item %d/%d: %s", idx + 1, total_discovered, exc)
                clicked = False

            if clicked:
                processed_this_cycle += 1
                self.elements_tested += 1
                logger.info(
                    "Clicked item %d/%d (%s: '%s')",
                    idx + 1,
                    total_discovered,
                    item.get("tag", "?"),
                    item.get("text", ""),
                )

            returned_from_redirect = await self._cleanup_after_click(
                context, page, target_url, settings.testing_worker_click_delay_ms, logger
            )

            # Re-tag DOM after returning from a redirect so the next item index stays valid
            if returned_from_redirect:
                page = self._primary_page
                context = self._context
                if page is None or context is None or page.is_closed():
                    break
                await self._discover_and_tag_items(
                    page,
                    settings.testing_worker_selectors,
                    settings.testing_worker_click_all,
                    settings.testing_worker_max_items,
                )

        # Reload ONLY after all items in the pass have been tested
        if not self._stop_event.is_set() and page is not None and not page.is_closed():
            if processed_this_cycle > 0 or settings.testing_worker_reload_every_cycle:
                await asyncio.sleep(max(0.1, settings.testing_worker_reload_delay_ms / 1000.0))
                await self._close_extra_tabs(context, page, logger)
                if _urls_differ(page.url, target_url):
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
                else:
                    await page.reload(wait_until="domcontentloaded", timeout=20000)
                self.reload_count += 1
                await asyncio.sleep(1.0)
                await self._close_extra_tabs(context, page, logger)
                logger.info(
                    "Post-pass page reload complete (reloads=%d, clicked=%d/%d).",
                    self.reload_count,
                    processed_this_cycle,
                    total_discovered,
                )

        return {
            "discovered": total_discovered,
            "processed": processed_this_cycle,
            "reloads": self.reload_count,
            "tabs_closed": self.tabs_closed,
            "redirects_recovered": self.redirects_recovered,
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
        try:
            if not primary.is_closed():
                await primary.bring_to_front()
        except Exception:
            pass


testing_worker = BackgroundTestingWorker()
