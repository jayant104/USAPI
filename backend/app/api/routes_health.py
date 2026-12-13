"""Health check and local-dev zero-config bootstrap endpoint."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.core.config import DATA_DIR, get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "usapi", "version": "0.1.0"}


@router.get("/v1/local/bootstrap")
async def local_bootstrap(request: Request) -> dict[str, str]:
    """Auto-provide local dev admin key ONLY to localhost clients in development mode."""
    settings = get_settings()
    client_host = request.client.host if request.client else ""
    if settings.env != "development" or client_host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="Local bootstrap is only available on localhost in development mode.")

    key_file = DATA_DIR / ".admin.key"
    if not key_file.exists():
        raise HTTPException(status_code=404, detail="Bootstrap key not initialized yet.")

    return {
        "server_url": f"http://localhost:{settings.port}",
        "api_key": key_file.read_text(encoding="utf-8").strip(),
    }
