"""Universal Web Engine: extract, batch research, interact, upload (with clean link extraction), and download."""

from __future__ import annotations

import asyncio
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from curl_cffi.requests import AsyncSession
from fastapi import HTTPException

from app.core.config import DATA_DIR
from app.core.ssrf import validate_outbound_url
from app.engines.browser_engine import browser_pool
from app.engines.guard import (
    attach_network_watcher,
    detect_interruption,
    dismiss_popups,
    inspect_page_interruption,
)
from app.engines.http_engine import filter_cookies_for_url, http_engine
from app.engines.inspector_engine import extract_semantic_map

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
# Strict phone pattern: requires country code (+), parentheses, or hyphenated/grouped digits; avoids decimals.
PHONE_RE = re.compile(
    r"(?<![\d.])(?:\+\d{1,3}[\s-]?(?:\(?\d{2,5}\)?[\s-]?){2,3}\d{3,5}|\(\d{2,4}\)[\s-]?\d{3,4}[\s-]?\d{3,4}|\d{3,4}-\d{3,4}-\d{3,4})(?![\d.])"
)
URL_RE = re.compile(r"https?://[^\s\"'<>()]+")
NOISE_URL_RE = re.compile(r"\.(css|js|mjs|map|woff2?|ttf|eot|ico)(\?|$)", re.I)


class _TextAndLinkParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[str] = []
        self.tel_numbers: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif t == "a":
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v.strip()
                    if href.startswith("tel:"):
                        self.tel_numbers.append(href[4:].strip())
                    elif not href.startswith(("#", "javascript:")):
                        self.links.append(urljoin(self.base_url, href))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._skip_depth == 0:
            cleaned = data.strip()
            if cleaned:
                self.text_parts.append(cleaned)


def extract_from_html(html: str, base_url: str, fields: list[str] | None = None) -> dict[str, Any]:
    """Extract clean title, phones, emails, links, and text from HTML."""
    wanted = set(fields or ["title", "phones", "emails", "links", "text"])
    parser = _TextAndLinkParser(base_url)
    parser.feed(html)

    full_text = re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()
    out: dict[str, Any] = {}

    if "title" in wanted:
        out["title"] = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    if "emails" in wanted:
        out["emails"] = sorted(set(EMAIL_RE.findall(full_text)))
    if "phones" in wanted:
        raw_phones = list(parser.tel_numbers) + [p.strip() for p in PHONE_RE.findall(full_text)]
        out["phones"] = sorted({p for p in raw_phones if 8 <= sum(c.isdigit() for c in p) <= 15})
    if "links" in wanted:
        seen: list[str] = []
        for link in parser.links:
            if link not in seen:
                seen.append(link)
            if len(seen) >= 50:
                break
        out["links"] = seen
    if "text" in wanted:
        out["text"] = full_text[:4000]

    return out


async def research_batch(
    urls: list[str],
    fields: list[str] | None = None,
    secret_bundle: dict[str, Any] | None = None,
    concurrency: int = 10,
) -> list[dict[str, Any]]:
    """Fetch multiple URLs in parallel using curl_cffi and extract structured fields."""
    sem = asyncio.Semaphore(concurrency)

    async def _one(url: str) -> dict[str, Any]:
        async with sem:
            try:
                res = await http_engine.execute(
                    method="GET",
                    url=url,
                    secret_bundle=secret_bundle,
                    timeout_seconds=15.0,
                )
                extracted = extract_from_html(res.body_text, url, fields=fields)
                return {
                    "url": url,
                    "success": 200 <= res.status_code < 400,
                    "status_code": res.status_code,
                    "latency_ms": res.latency_ms,
                    "data": extracted,
                }
            except Exception as exc:
                return {"url": url, "success": False, "error": str(exc), "data": {}}

    return list(await asyncio.gather(*(_one(u) for u in urls)))


async def download_file(
    url: str,
    secret_bundle: dict[str, Any] | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    """Download a file using Fast HTTP with SSRF validation, isolated cookies, and safe redirects."""
    current_url = validate_outbound_url(url)
    downloads_dir = DATA_DIR / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    headers: dict[str, str] = {}
    raw_cookies: list[dict[str, Any]] = []
    if secret_bundle:
        if isinstance(secret_bundle.get("headers"), dict):
            headers.update({str(k): str(v) for k, v in secret_bundle["headers"].items()})
        if secret_bundle.get("user_agent"):
            headers.setdefault("User-Agent", str(secret_bundle["user_agent"]))
        if isinstance(secret_bundle.get("cookies"), list):
            raw_cookies = secret_bundle["cookies"]

    started = time.perf_counter()
    async with AsyncSession(impersonate="chrome") as session:
        resp = None
        for _ in range(6):
            req_cookies = filter_cookies_for_url(raw_cookies, current_url)
            resp = await session.get(
                current_url, headers=headers, cookies=req_cookies, timeout=30.0, allow_redirects=False
            )
            if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                current_url = validate_outbound_url(urljoin(current_url, resp.headers["location"]))
                continue
            break
    latency_ms = int((time.perf_counter() - started) * 1000)
    assert resp is not None

    resolved_name = filename or Path(urlparse(url).path).name or f"download_{int(time.time())}.bin"
    safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", resolved_name)
    out_path = downloads_dir / safe_name
    out_path.write_bytes(resp.content)

    return {
        "success": 200 <= resp.status_code < 400,
        "status_code": resp.status_code,
        "latency_ms": latency_ms,
        "filename": safe_name,
        "file_path": str(out_path),
        "size_bytes": len(resp.content),
        "content_type": resp.headers.get("content-type", ""),
    }


def _extract_clean_result_links(
    before_links: set[str],
    after_links: list[str],
    input_values: list[str],
    body_text: str,
    origin_host: str,
    network_links: list[str] | None = None,
) -> list[str]:
    """Return only clean newly-generated share/result URLs without page clutter."""
    candidates: list[str] = []
    for u in network_links or []:
        if u not in before_links and not NOISE_URL_RE.search(u):
            candidates.append(u.rstrip(".,;"))

    for val in input_values:
        for u in URL_RE.findall(val):
            if not NOISE_URL_RE.search(u):
                candidates.append(u.rstrip(".,;"))

    for link in after_links:
        if link not in before_links and not NOISE_URL_RE.search(link):
            candidates.append(link)

    for u in URL_RE.findall(body_text):
        clean_u = u.rstrip(".,;")
        if clean_u not in before_links and not NOISE_URL_RE.search(clean_u):
            parsed = urlparse(clean_u)
            if parsed.netloc == origin_host or len(parsed.path) > 1:
                candidates.append(clean_u)

    deduped: list[str] = []
    for c in candidates:
        if c not in deduped:
            deduped.append(c)
    return deduped[:10]


async def _run_single_step(page: Any, step: dict[str, Any]) -> dict[str, Any] | None:
    stype = str(step.get("type", "")).lower()
    target = str(step.get("target", ""))
    if stype == "goto":
        target_url = str(step.get("url", target))
        validate_outbound_url(target_url)
        await page.goto(target_url, wait_until="domcontentloaded", timeout=15000)
    elif stype == "fill":
        loc = (
            page.locator(target)
            if target.startswith(("#", ".", "["))
            else page.get_by_placeholder(target).or_(page.get_by_label(target)).or_(page.get_by_role("searchbox"))
        )
        await loc.first.fill(str(step.get("value", "")), timeout=8000)
    elif stype == "click":
        loc = (
            page.locator(target)
            if target.startswith(("#", ".", "["))
            else page.get_by_role("button", name=target).or_(page.get_by_text(target))
        )
        await loc.first.click(timeout=8000)
    elif stype == "press":
        await page.keyboard.press(str(step.get("key", "Enter")))
    elif stype == "scroll":
        count = int(step.get("count", 5))
        scroll_target = str(step.get("target", ""))
        for _ in range(count):
            if scroll_target:
                await page.evaluate(
                    "(sel) => { const el = document.querySelector(sel); if (el) el.scrollBy(0, 800); else window.scrollBy(0, 800); }",
                    scroll_target,
                )
            else:
                await page.evaluate("() => window.scrollBy(0, 800)")
            await page.wait_for_timeout(int(step.get("delay_ms", 600)))
    elif stype == "wait":
        await page.wait_for_timeout(int(step.get("ms", 1000)))
    elif stype == "extract":
        html = await page.content()
        return extract_from_html(html, page.url, fields=step.get("fields"))
    return None


async def upload_and_get_links(
    url: str,
    file_path: str,
    secret_bundle: dict[str, Any] | None = None,
    base_url: str | None = None,
    target_selector: str | None = None,
    submit_selector: str | None = None,
    wait_ms: int = 5000,
    pre_steps: list[dict[str, Any]] | None = None,
    file_chooser_trigger: str | None = None,
    park_on_verification: bool = False,
    profile_key: str | None = None,
    resume_existing: tuple[Any, Any] | None = None,
) -> dict[str, Any]:
    """Upload a local file (supports pre_steps, file_chooser, resume_existing) and return clean links."""
    local_file = Path(file_path)
    if not local_file.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    started = time.perf_counter()
    context = None
    parked = False
    tracker = None
    try:
        if resume_existing is not None:
            context, page = resume_existing
            tracker = attach_network_watcher(page)
        else:
            context, page = await browser_pool.inspect_page(
                url=url, secret_bundle=secret_bundle, base_url=base_url or url, profile_key=profile_key
            )
            tracker = attach_network_watcher(page)
            status, kind = await inspect_page_interruption(page, tracker=tracker)
            if status == "verification_required":
                res_dict: dict[str, Any] = {
                    "success": False,
                    "status": "verification_required",
                    "verification_kind": kind,
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                    "final_url": page.url,
                    "error": f"Human verification ({kind}) required before upload.",
                    "primary_link": None,
                    "result_links": [],
                }
                if park_on_verification:
                    parked = True
                    res_dict["_parked"] = (context, page, [])
                return res_dict
        network_links: list[str] = []

        async def _on_response(resp: Any) -> None:
            try:
                if resp.request.method in ("POST", "PUT") and resp.status < 400:
                    text = await resp.text()
                    for u in URL_RE.findall(text):
                        if not NOISE_URL_RE.search(u):
                            network_links.append(u.replace("\\/", "/"))
            except Exception:
                pass

        page.on("response", lambda r: asyncio.create_task(_on_response(r)))

        for pstep in pre_steps or []:
            await _run_single_step(page, pstep)
            status, kind = await inspect_page_interruption(page, tracker=tracker)
            if status == "verification_required":
                res_dict = {
                    "success": False,
                    "status": "verification_required",
                    "verification_kind": kind,
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                    "final_url": page.url,
                    "error": f"Human verification ({kind}) required during upload.",
                    "primary_link": None,
                    "result_links": [],
                }
                if park_on_verification:
                    parked = True
                    res_dict["_parked"] = (context, page, [])
                return res_dict

        before_hrefs: set[str] = set(
            await page.evaluate("() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)")
        )

        if file_chooser_trigger:
            trigger_loc = (
                page.locator(file_chooser_trigger)
                if file_chooser_trigger.startswith(("#", ".", "["))
                else page.get_by_text(file_chooser_trigger, exact=False)
            )
            async with page.expect_file_chooser(timeout=10000) as fc_info:
                await trigger_loc.first.click(timeout=8000)
            fc = await fc_info.value
            await fc.set_files(str(local_file))
        else:
            file_input = page.locator(target_selector or 'input[type="file"]')
            if await file_input.count() > 0:
                await file_input.first.set_input_files(str(local_file), timeout=10000)
            else:
                fallback = page.get_by_text("select from your computer", exact=False).or_(
                    page.get_by_role("button", name="Upload")
                )
                if await fallback.count() == 0:
                    return {
                        "success": False,
                        "latency_ms": int((time.perf_counter() - started) * 1000),
                        "error": "No file input (<input type='file'>) or upload trigger found on this page.",
                        "primary_link": None,
                        "result_links": [],
                    }
                async with page.expect_file_chooser(timeout=10000) as fc_info:
                    await fallback.first.click(timeout=8000)
                fc = await fc_info.value
                await fc.set_files(str(local_file))

        # Smart wait-until-enabled for submit button
        submit_loc = None
        if submit_selector:
            submit_loc = page.locator(submit_selector).last
        else:
            auto_submit = page.locator(
                'button[type="submit"], input[type="submit"], button:has-text("Upload"), button:has-text("Submit")'
            )
            if await auto_submit.count() > 0 and await auto_submit.first.is_visible():
                submit_loc = auto_submit.first

        if submit_loc is not None:
            for _ in range(20):
                dis = await submit_loc.get_attribute("disabled")
                aria_dis = await submit_loc.get_attribute("aria-disabled")
                if dis is None and aria_dis != "true":
                    break
                await page.wait_for_timeout(500)
            await submit_loc.click(timeout=8000)

        # Poll for generated share link so we return immediately once ready
        origin_host = urlparse(page.url).netloc
        result_links: list[str] = []
        elapsed = 0
        max_wait = max(wait_ms, 2000)
        while elapsed < max_wait:
            await page.wait_for_timeout(500)
            elapsed += 500
            status, kind = await inspect_page_interruption(page, tracker=tracker)
            if status == "verification_required":
                res_dict = {
                    "success": False,
                    "status": "verification_required",
                    "verification_kind": kind,
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                    "final_url": page.url,
                    "error": f"Human verification ({kind}) required during upload.",
                    "primary_link": None,
                    "result_links": [],
                }
                if park_on_verification:
                    parked = True
                    res_dict["_parked"] = (context, page, [])
                return res_dict
            after_hrefs: list[str] = await page.evaluate(
                "() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)"
            )
            input_vals: list[str] = await page.evaluate(
                "() => Array.from(document.querySelectorAll('input, textarea')).map(el => el.value || '')"
            )
            body_text: str = await page.evaluate("() => document.body ? document.body.innerText : ''")
            result_links = _extract_clean_result_links(
                before_links=before_hrefs,
                after_links=after_hrefs,
                input_values=input_vals,
                body_text=body_text,
                origin_host=origin_host,
                network_links=network_links,
            )
            if result_links:
                break

        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "success": True,
            "latency_ms": latency_ms,
            "final_url": page.url,
            "primary_link": result_links[0] if result_links else (page.url if page.url != url else None),
            "result_links": result_links,
        }
    except HTTPException:
        raise
    except Exception as exc:
        if context is not None:
            try:
                status, kind = await inspect_page_interruption(page, tracker=tracker)
                if status == "verification_required":
                    res_dict = {
                        "success": False,
                        "status": "verification_required",
                        "verification_kind": kind,
                        "latency_ms": int((time.perf_counter() - started) * 1000),
                        "final_url": page.url,
                        "error": f"Human verification ({kind}) required.",
                        "primary_link": None,
                        "result_links": [],
                    }
                    if park_on_verification:
                        parked = True
                        res_dict["_parked"] = (context, page, [])
                    return res_dict
            except Exception:
                pass
        return {
            "success": False,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": str(exc),
            "primary_link": None,
            "result_links": [],
        }
    finally:
        if context is not None and not parked:
            await context.close()


async def interact_steps(
    url: str,
    steps: list[dict[str, Any]],
    secret_bundle: dict[str, Any] | None = None,
    base_url: str | None = None,
    park_on_verification: bool = False,
    resume_existing: tuple[Any, Any, list[dict[str, Any]]] | None = None,
    profile_key: str | None = None,
) -> dict[str, Any]:
    """Execute multi-step browser actions with Self-Healing Guard (popups, CAPTCHA/OTP/Login, replan)."""
    started = time.perf_counter()
    context = None
    parked = False
    extracted: dict[str, Any] = {}
    popups_dismissed = 0
    try:
        if resume_existing is not None:
            context, page, steps = resume_existing
            tracker = attach_network_watcher(page)
        else:
            context, page = await browser_pool.inspect_page(
                url=url, secret_bundle=secret_bundle, base_url=base_url or url, profile_key=profile_key
            )
            tracker = attach_network_watcher(page)
            status, kind = await inspect_page_interruption(page, tracker=tracker)
            if status == "verification_required":
                res_dict: dict[str, Any] = {
                    "success": False,
                    "status": "verification_required",
                    "verification_kind": kind,
                    "latency_ms": int((time.perf_counter() - started) * 1000),
                    "final_url": page.url,
                    "error": f"Human verification ({kind}) required.",
                    "extracted": extracted,
                }
                if park_on_verification:
                    parked = True
                    res_dict["_parked"] = (context, page, steps)
                return res_dict

        for idx, step in enumerate(steps):
            try:
                res = await _run_single_step(page, step)
                if res is not None:
                    extracted = res
                status, kind = await inspect_page_interruption(page, tracker=tracker)
                if status == "verification_required":
                    res_dict = {
                        "success": False,
                        "status": "verification_required",
                        "verification_kind": kind,
                        "latency_ms": int((time.perf_counter() - started) * 1000),
                        "final_url": page.url,
                        "error": f"Human verification ({kind}) detected.",
                        "extracted": extracted,
                    }
                    if park_on_verification:
                        parked = True
                        res_dict["_parked"] = (context, page, steps[idx + 1 :])
                    return res_dict
            except HTTPException:
                raise
            except Exception as step_err:
                interruption, kind = await inspect_page_interruption(page, tracker=tracker)
                if interruption == "verification_required":
                    res_dict = {
                        "success": False,
                        "status": "verification_required",
                        "verification_kind": kind,
                        "latency_ms": int((time.perf_counter() - started) * 1000),
                        "final_url": page.url,
                        "error": f"Human verification ({kind}) detected.",
                        "extracted": extracted,
                    }
                    if park_on_verification:
                        parked = True
                        res_dict["_parked"] = (context, page, steps[idx:])
                    return res_dict
                if interruption == "waiting":
                    await page.wait_for_timeout(4000)

                # Attempt popup/overlay dismissal and retry the step once
                popups_dismissed += await dismiss_popups(page)
                try:
                    res = await _run_single_step(page, step)
                    if res is not None:
                        extracted = res
                except Exception:
                    smap = await extract_semantic_map(page)
                    return {
                        "success": False,
                        "status": "needs_replan",
                        "latency_ms": int((time.perf_counter() - started) * 1000),
                        "final_url": page.url,
                        "popups_dismissed": popups_dismissed,
                        "error": str(step_err),
                        "semantic_map": smap,
                        "extracted": extracted,
                    }

        if not extracted:
            html = await page.content()
            extracted = extract_from_html(html, page.url, fields=["title", "links", "text"])

        return {
            "success": True,
            "status": "completed",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "final_url": page.url,
            "popups_dismissed": popups_dismissed,
            "extracted": extracted,
        }
    except HTTPException:
        raise
    except Exception as exc:
        return {
            "success": False,
            "status": "error",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "final_url": "",
            "error": str(exc),
            "extracted": extracted,
        }
    finally:
        if context is not None and not parked:
            await context.close()
