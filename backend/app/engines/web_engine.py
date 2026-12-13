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

from app.core.config import DATA_DIR
from app.engines.browser_engine import browser_pool
from app.engines.http_engine import _cookies_to_dict, http_engine

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?)\d{3,4}[\s.-]?\d{3,4}")
URL_RE = re.compile(r"https?://[^\s\"'<>()]+")
NOISE_URL_RE = re.compile(r"\.(css|js|png|jpe?g|gif|svg|webp|ico|woff2?)(\?|$)", re.I)


class _TextAndLinkParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif t == "a":
            for k, v in attrs:
                if k.lower() == "href" and v and not v.startswith(("#", "javascript:")):
                    self.links.append(urljoin(self.base_url, v.strip()))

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
        raw_phones = [p.strip() for p in PHONE_RE.findall(full_text)]
        out["phones"] = sorted({p for p in raw_phones if sum(c.isdigit() for c in p) >= 8})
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
    """Download a file using Fast HTTP with session cookies/headers."""
    downloads_dir = DATA_DIR / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    if secret_bundle:
        if isinstance(secret_bundle.get("headers"), dict):
            headers.update({str(k): str(v) for k, v in secret_bundle["headers"].items()})
        if secret_bundle.get("user_agent"):
            headers.setdefault("User-Agent", str(secret_bundle["user_agent"]))
        if isinstance(secret_bundle.get("cookies"), list):
            cookies.update(_cookies_to_dict(secret_bundle["cookies"]))

    started = time.perf_counter()
    async with AsyncSession(impersonate="chrome") as session:
        resp = await session.get(url, headers=headers, cookies=cookies, timeout=30.0)
    latency_ms = int((time.perf_counter() - started) * 1000)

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
) -> list[str]:
    """Return only clean newly-generated share/result URLs without page clutter."""
    candidates: list[str] = []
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


async def upload_and_get_links(
    url: str,
    file_path: str,
    secret_bundle: dict[str, Any] | None = None,
    base_url: str | None = None,
    target_selector: str | None = None,
    submit_selector: str | None = None,
    wait_ms: int = 3000,
) -> dict[str, Any]:
    """Upload a local file via Playwright and return clean generated result links."""
    local_file = Path(file_path)
    if not local_file.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    started = time.perf_counter()
    context, page = await browser_pool.inspect_page(
        url=url, secret_bundle=secret_bundle, base_url=base_url or url
    )
    try:
        before_hrefs: set[str] = set(
            await page.evaluate("() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)")
        )

        file_input = page.locator(target_selector or 'input[type="file"]').first
        await file_input.set_input_files(str(local_file))

        if submit_selector:
            await page.locator(submit_selector).first.click()
        else:
            auto_submit = page.locator(
                'button[type="submit"], input[type="submit"], button:has-text("Upload"), button:has-text("Submit")'
            )
            if await auto_submit.count() > 0 and await auto_submit.first.is_visible():
                await auto_submit.first.click()

        await page.wait_for_timeout(wait_ms)

        after_hrefs: list[str] = await page.evaluate(
            "() => Array.from(document.querySelectorAll('a[href]')).map(a => a.href)"
        )
        input_vals: list[str] = await page.evaluate(
            "() => Array.from(document.querySelectorAll('input, textarea')).map(el => el.value || '')"
        )
        body_text: str = await page.evaluate("() => document.body ? document.body.innerText : ''")
        origin_host = urlparse(page.url).netloc

        result_links = _extract_clean_result_links(
            before_links=before_hrefs,
            after_links=after_hrefs,
            input_values=input_vals,
            body_text=body_text,
            origin_host=origin_host,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        return {
            "success": True,
            "latency_ms": latency_ms,
            "final_url": page.url,
            "primary_link": result_links[0] if result_links else (page.url if page.url != url else None),
            "result_links": result_links,
        }
    finally:
        await context.close()


async def interact_steps(
    url: str,
    steps: list[dict[str, Any]],
    secret_bundle: dict[str, Any] | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """Execute multi-step browser actions (fill, click, wait, extract) in one session."""
    started = time.perf_counter()
    context, page = await browser_pool.inspect_page(
        url=url, secret_bundle=secret_bundle, base_url=base_url or url
    )
    extracted: dict[str, Any] = {}
    try:
        for step in steps:
            stype = str(step.get("type", "")).lower()
            target = str(step.get("target", ""))
            if stype == "fill":
                loc = page.locator(target) if target.startswith(("#", ".", "[")) else page.get_by_placeholder(target).or_(page.get_by_label(target))
                await loc.first.fill(str(step.get("value", "")))
            elif stype == "click":
                loc = page.locator(target) if target.startswith(("#", ".", "[")) else page.get_by_role("button", name=target).or_(page.get_by_text(target))
                await loc.first.click()
            elif stype == "wait":
                await page.wait_for_timeout(int(step.get("ms", 1000)))
            elif stype == "extract":
                html = await page.content()
                extracted = extract_from_html(html, page.url, fields=step.get("fields"))

        if not extracted:
            html = await page.content()
            extracted = extract_from_html(html, page.url, fields=["title", "links", "text"])

        return {
            "success": True,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "final_url": page.url,
            "extracted": extracted,
        }
    finally:
        await context.close()
