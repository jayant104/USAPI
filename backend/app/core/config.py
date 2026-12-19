"""Application settings and key management."""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = BACKEND_DIR / "data"
DEFAULT_TARGET_WEBSITE_URL = "https://albumlyapp.com/"


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_prefix="USAPI_",
        env_file=str(BACKEND_DIR.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000
    database_url: str = f"sqlite+aiosqlite:///{(DATA_DIR / 'usapi.db').as_posix()}"
    master_key: str = ""
    admin_key: str = ""
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    allow_localhost_targets: bool = False
    max_browser_contexts: int = 4

    # Background browser testing worker defaults (work out-of-the-box without .env)
    target_website_url: str = os.environ.get("TARGET_WEBSITE_URL", DEFAULT_TARGET_WEBSITE_URL)
    testing_worker_enabled: bool = True
    testing_worker_headless: bool = True
    testing_worker_click_all: bool = True
    testing_worker_cycle_ms: int = 1500
    testing_worker_click_delay_ms: int = 400
    testing_worker_reload_delay_ms: int = 500
    testing_worker_reload_every_cycle: bool = True
    testing_worker_max_items: int = 50
    testing_worker_selectors: str = (
        'button,[role="button"],a[href],input[type="button"],input[type="submit"],'
        '[onclick],.btn,[data-usapi-test]'
    )
    testing_worker_log_file: str = str(DATA_DIR / "logs" / "testing_worker.log")

    def resolve_target_website_url(self) -> str:
        """Resolve target URL from env/.env if overridden, otherwise use DEFAULT_TARGET_WEBSITE_URL."""
        configured = self.target_website_url.strip()
        if configured and configured != DEFAULT_TARGET_WEBSITE_URL:
            return configured

        env_val = os.environ.get("TARGET_WEBSITE_URL", "").strip()
        if env_val:
            return env_val

        env_path = BACKEND_DIR.parent / ".env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and line.startswith("TARGET_WEBSITE_URL="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val

        return configured or DEFAULT_TARGET_WEBSITE_URL

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    def resolve_master_key(self) -> bytes:
        """Return a 32-byte AES-256 key, auto-generating one in local dev if unset."""
        if self.master_key:
            raw = base64.urlsafe_b64decode(self.master_key.encode("utf-8"))
            if len(raw) != 32:
                raise ValueError("USAPI_MASTER_KEY must decode to exactly 32 bytes.")
            return raw

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        key_file = DATA_DIR / ".master.key"
        if key_file.exists():
            encoded = key_file.read_text(encoding="utf-8").strip()
            raw = base64.urlsafe_b64decode(encoded.encode("utf-8"))
            if len(raw) == 32:
                return raw

        raw = os.urandom(32)
        key_file.write_text(base64.urlsafe_b64encode(raw).decode("utf-8"), encoding="utf-8")
        return raw


@lru_cache
def get_settings() -> Settings:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return Settings()
