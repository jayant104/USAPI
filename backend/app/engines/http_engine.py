"""Tier 1: Fast HTTP Engine using curl_cffi with browser TLS impersonation."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from curl_cffi.requests import AsyncSession


@dataclass
class HttpExecutionResult:
    status_code: int
    headers: dict[str, str]
    body_text: str
    json_data: Any | None
    latency_ms: int
    classification: str


def _cookies_to_dict(cookies: list[dict[str, Any]]) -> dict[str, str]:
    jar: dict[str, str] = {}
    for cookie in cookies:
        name = cookie.get("name")
        value = cookie.get("value")
        if name and value is not None:
            jar[str(name)] = str(value)
    return jar


def classify_response(status_code: int, body_text: str) -> str:
    """Classify HTTP response into USAPI execution states."""
    if status_code in (401, 403):
        lower = body_text.lower()
        if any(marker in lower for marker in ("captcha", "verify", "challenge", "turnstile", "mfa", "otp")):
            return "verification_required"
        return "auth_expired"
    if status_code == 429:
        return "rate_limited"
    if 200 <= status_code < 400:
        return "ok"
    return "error"


class FastHttpEngine:
    """Executes fast async HTTP requests with browser TLS impersonation."""

    def __init__(self, impersonate: str = "chrome") -> None:
        self._impersonate = impersonate
        self._session: AsyncSession | None = None

    async def _get_session(self) -> AsyncSession:
        if self._session is None:
            self._session = AsyncSession(impersonate=self._impersonate)
        return self._session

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
        """Send an HTTP request injecting decrypted session cookies & headers."""
        session = await self._get_session()
        merged_headers: dict[str, str] = {}
        cookies: dict[str, str] = {}

        if secret_bundle:
            if isinstance(secret_bundle.get("headers"), dict):
                merged_headers.update({str(k): str(v) for k, v in secret_bundle["headers"].items()})
            if secret_bundle.get("user_agent"):
                merged_headers.setdefault("User-Agent", str(secret_bundle["user_agent"]))
            if isinstance(secret_bundle.get("cookies"), list):
                cookies.update(_cookies_to_dict(secret_bundle["cookies"]))

        if headers:
            merged_headers.update(headers)

        started = time.perf_counter()
        response = await session.request(
            method=method.upper(),
            url=url,
            headers=merged_headers,
            cookies=cookies,
            params=params,
            json=json_body,
            data=data_body,
            timeout=timeout_seconds,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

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
            classification=classify_response(response.status_code, body_text),
        )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None


http_engine = FastHttpEngine()
