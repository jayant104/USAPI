"""Website registration and management endpoints."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import check_website_permission, require_api_key
from app.db.models import ApiKey, Website
from app.db.session import get_db

router = APIRouter(prefix="/v1/websites", tags=["websites"])


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "site"


class CreateWebsiteRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=4, max_length=500)
    slug: str | None = Field(default=None, max_length=80)
    adapter_type: str = Field(default="auto", max_length=40)


class WebsiteResponse(BaseModel):
    id: str
    slug: str
    name: str
    domain: str
    base_url: str
    adapter_type: str
    status: str
    created_at: datetime


@router.post("", response_model=WebsiteResponse, status_code=status.HTTP_201_CREATED)
async def create_website(
    payload: CreateWebsiteRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[ApiKey, Depends(require_api_key)],
) -> WebsiteResponse:
    parsed = urlparse(payload.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="base_url must be a valid http:// or https:// URL.",
        )

    domain = parsed.hostname or parsed.netloc
    slug = _slugify(payload.slug or domain)

    existing = await db.execute(select(Website).where(Website.slug == slug))
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Website with slug '{slug}' already exists.",
        )

    website = Website(
        slug=slug,
        name=payload.name,
        domain=domain,
        base_url=payload.base_url.rstrip("/"),
        adapter_type=payload.adapter_type,
        status="connected",
    )
    db.add(website)
    await db.commit()
    await db.refresh(website)
    return WebsiteResponse.model_validate(website, from_attributes=True)


@router.get("", response_model=list[WebsiteResponse])
async def list_websites(
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> list[WebsiteResponse]:
    result = await db.execute(select(Website).order_by(Website.created_at.desc()))
    websites = result.scalars().all()
    if not api_key.is_admin and api_key.allowed_websites.strip() != "*":
        allowed = {w.strip() for w in api_key.allowed_websites.split(",") if w.strip()}
        websites = [w for w in websites if w.slug in allowed]
    return [WebsiteResponse.model_validate(w, from_attributes=True) for w in websites]


@router.get("/{website_id}", response_model=WebsiteResponse)
async def get_website(
    website_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> WebsiteResponse:
    result = await db.execute(select(Website).where(Website.id == website_id))
    website = result.scalar_one_or_none()
    if not website:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Website not found.")
    check_website_permission(api_key, website.slug)
    return WebsiteResponse.model_validate(website, from_attributes=True)


@router.delete("/{website_id}")
async def delete_website(
    website_id: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    api_key: Annotated[ApiKey, Depends(require_api_key)],
) -> dict[str, str]:
    result = await db.execute(select(Website).where(Website.id == website_id))
    website = result.scalar_one_or_none()
    if not website:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Website not found.")
    check_website_permission(api_key, website.slug)
    await db.delete(website)
    await db.commit()
    return {"status": "deleted", "id": website_id}
