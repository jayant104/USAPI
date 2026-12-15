"""SQLAlchemy ORM models for USAPI."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class Base(DeclarativeBase):
    pass


class Website(Base):
    """Registered target website and its adapter metadata."""

    __tablename__ = "websites"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("web"))
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    domain: Mapped[str] = mapped_column(String(255), index=True)
    base_url: Mapped[str] = mapped_column(String(500))
    adapter_type: Mapped[str] = mapped_column(String(40), default="auto")
    status: Mapped[str] = mapped_column(String(32), default="connected")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    sessions: Mapped[list["SessionRecord"]] = relationship(
        back_populates="website", cascade="all, delete-orphan"
    )


class SessionRecord(Base):
    """Lifecycle metadata for an imported or browser-backed authentication session."""

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ses"))
    website_id: Mapped[str] = mapped_column(ForeignKey("websites.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(120), default="default")
    auth_method: Mapped[str] = mapped_column(String(40), default="extension_import")
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    cookie_count: Mapped[int] = mapped_column(Integer, default=0)
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    website: Mapped["Website"] = relationship(back_populates="sessions")
    credential: Mapped["EncryptedCredential | None"] = relationship(
        back_populates="session", uselist=False, cascade="all, delete-orphan"
    )


class EncryptedCredential(Base):
    """AES-256-GCM encrypted session state (cookies, localStorage, tokens)."""

    __tablename__ = "encrypted_credentials"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("crd"))
    session_id: Mapped[str] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), unique=True, index=True
    )
    nonce: Mapped[bytes] = mapped_column(LargeBinary(12))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    session: Mapped["SessionRecord"] = relationship(back_populates="credential")


class ApiKey(Base):
    """Hashed USAPI API keys with website-level scopes."""

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("key"))
    name: Mapped[str] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(24), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    allowed_websites: Mapped[str] = mapped_column(Text, default="*")
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, default=120)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RequestLog(Base):
    """Audit and latency tracking for API requests (never stores raw secrets)."""

    __tablename__ = "request_logs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("req"))
    api_key_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    website_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    operation: Mapped[str] = mapped_column(String(120))
    tier: Mapped[str] = mapped_column(String(24), default="http")
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdapterSpec(Base):
    """Compiled YAML/JSON adapter operations and semantic map for a website."""

    __tablename__ = "adapter_specs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("adp"))
    website_id: Mapped[str] = mapped_column(
        ForeignKey("websites.id", ondelete="CASCADE"), unique=True, index=True
    )
    yaml_spec: Mapped[str] = mapped_column(Text)
    semantic_map_json: Mapped[str] = mapped_column(Text, default="{}")
    operation_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class VerificationJob(Base):
    """One-time human verification job (CAPTCHA, OTP, MFA, re-auth)."""

    __tablename__ = "verification_jobs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("ver"))
    website_id: Mapped[str] = mapped_column(ForeignKey("websites.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    verification_type: Mapped[str] = mapped_column(String(40), default="human_action")
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    target_url: Mapped[str] = mapped_column(String(1000))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SiteSkill(Base):
    """Learned reusable action playbook for a website goal (Self-Healing Skill Memory)."""

    __tablename__ = "site_skills"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("skl"))
    website_id: Mapped[str] = mapped_column(ForeignKey("websites.id", ondelete="CASCADE"), index=True)
    goal: Mapped[str] = mapped_column(String(200), index=True)
    action_type: Mapped[str] = mapped_column(String(32), default="interact")
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    steps_json: Mapped[str] = mapped_column(Text, default="[]")
    success_count: Mapped[int] = mapped_column(Integer, default=1)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
