"""Verification tests for the integrated background headless browser testing worker."""

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.engines.testing_worker import (
    BackgroundTestingWorker,
    is_authorized_first_party_candidate,
)
from app.main import create_app


class _FirstPartyTestHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/popup":
            body = b"<html><body><h1>Popup Page</h1></body></html>"
        else:
            body = (
                b"<html><body>"
                b'<a data-usapi-test="1" href="/popup" target="_blank">First Party Popup</a>'
                b'<button data-usapi-test="2" onclick="document.body.dataset.clicked=1">First Party Button</button>'
                b'<a data-usapi-test="3" href="https://bicea.org/ad" target="_blank">Third Party Ad</a>'
                b"</body></html>"
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def local_test_site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FirstPartyTestHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        server.shutdown()
        server.server_close()


def test_third_party_ad_guard_blocks_external_and_ad_markers() -> None:
    assert is_authorized_first_party_candidate("https://albumlyapp.com/", "/test", False) is True
    assert is_authorized_first_party_candidate("https://albumlyapp.com/", "#action", False) is True
    assert (
        is_authorized_first_party_candidate(
            "https://albumlyapp.com/", "https://bicea.org/22/abc", False
        )
        is False
    )
    assert (
        is_authorized_first_party_candidate("https://albumlyapp.com/", "/ok", True) is False
    )


async def test_worker_headless_testing_closes_popups_and_prevents_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_test_site: str
) -> None:
    log_file = tmp_path / "worker.log"
    lock_file = tmp_path / "worker.lock"
    monkeypatch.setenv("TARGET_WEBSITE_URL", local_test_site)
    monkeypatch.setenv("USAPI_TESTING_WORKER_ENABLED", "true")
    monkeypatch.setenv("USAPI_TESTING_WORKER_LOG_FILE", str(log_file))
    get_settings.cache_clear()

    worker = BackgroundTestingWorker(lock_file=lock_file)
    try:
        started = await worker.start()
        assert started is True
        assert worker.is_running is True

        # Duplicate start must be rejected
        duplicate = await worker.start()
        assert duplicate is False

        # Second independent instance must also be blocked by PID lock
        second_worker = BackgroundTestingWorker(lock_file=lock_file)
        assert await second_worker.start() is False

        # Wait briefly for at least one headless cycle to execute
        for _ in range(30):
            if worker.elements_tested >= 2 and worker.tabs_closed >= 1:
                break
            await asyncio.sleep(0.25)

        assert worker.elements_tested >= 2
        assert worker.tabs_closed >= 1
        assert worker.reload_count >= 1
        assert worker._primary_page is not None and not worker._primary_page.is_closed()
        assert log_file.exists()
        log_text = log_file.read_text(encoding="utf-8")
        assert "Worker startup initiated" in log_text
        assert "Cycle complete" in log_text
    finally:
        await worker.stop()
        assert worker.is_running is False
        assert not lock_file.exists()
        get_settings.cache_clear()


async def test_usapi_lifespan_starts_and_stops_worker_and_preserves_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_test_site: str
) -> None:
    log_file = tmp_path / "lifespan_worker.log"
    monkeypatch.setenv("TARGET_WEBSITE_URL", local_test_site)
    monkeypatch.setenv("USAPI_TESTING_WORKER_ENABLED", "true")
    monkeypatch.setenv("USAPI_TESTING_WORKER_LOG_FILE", str(log_file))
    get_settings.cache_clear()

    app = create_app()
    from app.engines.testing_worker import testing_worker

    orig_lock = testing_worker._lock_file
    testing_worker._lock_file = tmp_path / "lifespan.lock"
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                resp = await client.get("/health")
                assert resp.status_code == 200
                assert resp.json()["status"] == "ok"

            assert testing_worker.is_running is True

        assert testing_worker.is_running is False
        assert "Worker shutdown complete" in log_file.read_text(encoding="utf-8")
    finally:
        testing_worker._lock_file = orig_lock
        get_settings.cache_clear()


async def test_continuous_reload_works_on_clean_page_and_skips_ad_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, local_test_site: str
) -> None:
    log_file = tmp_path / "reload_worker.log"
    lock_file = tmp_path / "reload_worker.lock"
    monkeypatch.setenv("TARGET_WEBSITE_URL", local_test_site)
    monkeypatch.setenv("USAPI_TESTING_WORKER_ENABLED", "true")
    monkeypatch.setenv("USAPI_TESTING_WORKER_RELOAD_EVERY_CYCLE", "true")
    monkeypatch.setenv("USAPI_TESTING_WORKER_SELECTORS", "#nonexistent-selector")
    monkeypatch.setenv("USAPI_TESTING_WORKER_LOG_FILE", str(log_file))
    get_settings.cache_clear()

    worker = BackgroundTestingWorker(lock_file=lock_file)
    try:
        await worker._launch_browser()
        assert worker._primary_page is not None
        await worker._primary_page.goto(local_test_site, wait_until="domcontentloaded")
        res_clean = await worker.run_single_cycle(local_test_site)
        assert res_clean["processed"] == 0
        assert res_clean["reloads"] == 1

        # Simulate a page with a third-party ad script tag
        await worker._primary_page.set_content(
            '<html><body><script data-src="https://bicea.org/22/test" src="https://bicea.org/22/test"></script></body></html>'
        )
        res_ad = await worker.run_single_cycle(local_test_site)
        assert res_ad["reloads"] == 1  # Must not increment
        assert "Continuous reload skipped" in log_file.read_text(encoding="utf-8")
    finally:
        await worker._close_browser()
        get_settings.cache_clear()
