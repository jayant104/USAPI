"""SiteSkill memory helpers: save, match, and update learned website playbooks."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import SiteSkill, utcnow


def normalize_goal(goal: str) -> str:
    return re.sub(r"\s+", " ", goal.strip().lower())[:200]


async def find_skill(db: AsyncSession, website_id: str, goal: str) -> SiteSkill | None:
    """Find a learned skill by exact or keyword-overlapping goal on a website."""
    norm = normalize_goal(goal)
    skills = (
        await db.execute(
            select(SiteSkill)
            .where(SiteSkill.website_id == website_id)
            .order_by(SiteSkill.success_count.desc(), SiteSkill.last_used_at.desc())
        )
    ).scalars().all()

    for s in skills:
        if normalize_goal(s.goal) == norm:
            return s

    goal_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", norm)}
    if not goal_tokens:
        return None
    for s in skills:
        s_tokens = {t for t in re.findall(r"[a-z0-9]{3,}", normalize_goal(s.goal))}
        if goal_tokens and len(goal_tokens & s_tokens) >= max(1, len(goal_tokens) // 2):
            return s
    return None


async def upsert_skill(
    db: AsyncSession,
    website_id: str,
    goal: str,
    action_type: str,
    url: str | None,
    steps: list[dict[str, Any]],
) -> SiteSkill:
    """Create or update a learned SiteSkill."""
    norm = normalize_goal(goal)
    existing = await find_skill(db, website_id, norm)
    if existing and normalize_goal(existing.goal) == norm:
        existing.action_type = action_type
        existing.url = url
        existing.steps_json = json.dumps(steps)
        existing.success_count += 1
        existing.last_used_at = utcnow()
        await db.commit()
        await db.refresh(existing)
        return existing

    skill = SiteSkill(
        website_id=website_id,
        goal=norm,
        action_type=action_type,
        url=url,
        steps_json=json.dumps(steps),
        success_count=1,
        fail_count=0,
    )
    db.add(skill)
    await db.commit()
    await db.refresh(skill)
    return skill
