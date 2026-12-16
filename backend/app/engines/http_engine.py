"""Tier 1: Fast HTTP Engine using curl_cffi with browser TLS impersonation and RFC 6265 cookie isolation."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

from curl_cffi.requests import AsyncSession

from app.core.ssrf import validate_outbound_url
from app.engines.guard import classify_http_challenge

_MAX_REDIRECTS = 5


@dataclass
class HttpExecutionResult:
    status_code: int
    headers: dict[str, str]
    body_text: str
    json_data: Any | None
    latency_ms: int
    classification: str


def _domain_matches(host: str, cookie_domain: str) -> bool:
    h = host.lower()
    cd = cookie_domain.lower().lstrip(".")
    if not cd:
        return True
    return h == cd or h.endswith(f".{cd}")


def _path_matches(req_path: str, cookie_path: str) -> bool:
    cp = cookie_path or "/"
    if not req_path.startswith(cp):
        return False
    return cp.endswith("/") or len(req_path) == len(cp) or req_path[len(cp)] == "/"


def filter_cookies_for_url(cookies: list[dict[str, Any]], target_url: str) -> dict[str, str]:
    """Return only cookies valid for target_url (domain, path, Secure, expiry)."""
    parsed = urlparse(target_url)
    host = parsed.hostname or ""
    req_path = parsed.path or "/"
    is_https = parsed.scheme == "https"
    now = time.time()

    jar: dict[str, str] = {}
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        if not name or value is None:
            continue

        expires = cookie.get("expires")
        if isinstance(expires, (int, float)) and expires > 0 and expires < now:
            continue

        if bool(cookie.get("secure", False)) and not is_https:
            continue

        c_domain = str(cookie.get("domain") or "")
        if c_domain and not _domain_matches(host, c_domain):
            continue

        c_path = str(cookie.get("path") or "/")
        if not _path_matches(req_path, c_path):
            continue

        jar[str(name)] = str(value)
    return jar


def _cookies_to_dict(cookies: list[dict[str, Any]]) -> dict[str, str]:
    jar: dict[str, str] = {}
    for cookie in cookies:
        name = cookie.get("name")
        value = cookie.get("value")
        if name and value is not None:
            jar[str(name)] = str(value)
    return jar


def classify_response(
    status_code: int,
    body_text: str,
    url: str = "",
    headers: dict[str, str] | None = None,
) -> str:
    """Classify HTTP response into USAPI execution states using shared challenge rules."""
    return classify_http_challenge(status_code=status_code, body_text=body_text, url=url, headers=headers)


class FastHttpEngine:
    """Executes fast async HTTP requests with pooled TCP/TLS connections and strict cookie isolation."""

    def __init__(self, impersonate: str = "chrome") -> None:
        self._impersonate = impersonate
        self._sessions: dict[int, AsyncSession] = {}

    def _get_session(self) -> AsyncSession:
        loop_id = id(asyncio.get_running_loop())
        sess = self._sessions.get(loop_id)
        if sess is None:
            sess = AsyncSession(impersonate=self._impersonate, max_clients=32)
            self._sessions[loop_id] = sess
        return sess

    async def execute(
        self,
        method: str,
        url: str,
        secret_bundle: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        data_body: dict[str, Any] | None = None,
        timeout_seconds: float = 15.0,
    ) -> HttpExecutionResult:
        """Send an HTTP request with SSRF validation, isolated per-request cookies, and pooled connections."""
        current_url = validate_outbound_url(url)
        current_method = method.upper()
        merged_headers: dict[str, str] = {}

        if secret_bundle:
            if isinstance(secret_bundle.get("headers"), dict):
                merged_headers.update({str(k): str(v) for k, v in secret_bundle["headers"].items()})
            if secret_bundle.get("user_agent"):
                merged_headers.setdefault("User-Agent", str(secret_bundle["user_agent"]))

        if headers:
            merged_headers.update(headers)

        raw_cookies = secret_bundle.get("cookies") if secret_bundle and isinstance(secret_bundle.get("cookies"), list) else []

        started = time.perf_counter()
        session = self._get_session()
        response = None
        for hop in range(_MAX_REDIRECTS + 1):
            req_cookies = filter_cookies_for_url(raw_cookies, current_url)
            hop_headers = dict(merged_headers)
            if req_cookies:
                hop_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in req_cookies.items())
            try:
                session.cookies.clear()
            except Exception:
                pass
            response = await session.request(
                method=current_method,
                url=current_url,
                headers=hop_headers,
                params=params if hop == 0 else None,
                json=json_body if hop == 0 else None,
                data=data_body if hop == 0 else None,
                timeout=timeout_seconds,
                allow_redirects=False,
            )
            try:
                session.cookies.clear()
            except Exception:
                pass
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                next_url = urljoin(current_url, response.headers["location"])
                current_url = validate_outbound_url(next_url)
                if response.status_code == 303 or (response.status_code in (301, 302) and current_method == "POST"):
                    current_method = "GET"
                continue
            break

        latency_ms = int((time.perf_counter() - started) * 1000)
        assert response is not None

        body_text = response.text
        json_data: Any | None = None
        try:
            json_data = response.json()
        except Exception:
            json_data = None

        return HttpExecutionResult(
            status_code=response.status_code,
            headers=dict(response.headers),
            body_text=body_text,
            json_data=json_data,
            latency_ms=latency_ms,
            classification=classify_response(
                response.status_code,
                body_text,
                url=current_url,
                headers=dict(response.headers),
            ),
        )

    async def close(self) -> None:
        for sess in list(self._sessions.values()):
            try:
                await sess.close()
            except Exception:
                pass
        self._sessions.clear()


http_engine = FastHttpEngine()
