"""User profile & commercialization quota inspection/update routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    get_current_user,
    get_daily_limit_for_user,
    get_free_daily_advanced_remaining,
    get_free_daily_basic_remaining,
    refresh_daily_quota_if_needed,
    resolve_profile_role,
)
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.user import UserProfile
from backend.app.schemas.resume_profile import (
    UserProfilePatchRequest,
    UserProfileResponse,
)

router = APIRouter(prefix="/api/profile", tags=["profile"])


def _to_profile_response(
    user: UserProfile,
    settings: Settings,
    *,
    role: Literal["user", "admin"] = "user",
) -> UserProfileResponse:
    return UserProfileResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        education_level=user.education_level,
        graduation_cohort=user.graduation_cohort,
        onboarding_completed=bool(user.onboarding_completed),
        role=role,
        is_unlimited=(role == "admin"),
        target_cities=list(user.target_cities or []),
        target_categories=list(user.target_categories or []),
        target_job_types=list(user.target_job_types or []),
        available_months=user.available_months,
        expected_salary_min=user.expected_salary_min,
        plan_tier=user.plan_tier,
        credits=user.credits,
        daily_llm_calls=user.daily_llm_calls,
        daily_quota_limit=get_daily_limit_for_user(user, settings),
        free_daily_advanced_remaining=get_free_daily_advanced_remaining(user, settings),
        free_daily_basic_remaining=get_free_daily_basic_remaining(user, settings),
        free_daily_basic_limit=get_daily_limit_for_user(user, settings),
        daily_quota_reset_date=user.daily_quota_reset_date,
        contact_name=user.contact_name,
        contact_email=user.contact_email,
        contact_phone=user.contact_phone,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


@router.get("", response_model=UserProfileResponse)
async def get_profile(
    user: UserProfile = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> UserProfileResponse:
    if refresh_daily_quota_if_needed(user):
        await db.commit()
    role = await resolve_profile_role(db, user, settings)
    return _to_profile_response(user, settings, role=role)


def _apply_profile_patch(user: UserProfile, patch: UserProfilePatchRequest) -> None:
    fields = patch.model_fields_set
    if "education_level" in fields:
        user.education_level = patch.education_level
    if "graduation_cohort" in fields:
        user.graduation_cohort = patch.graduation_cohort
    if "onboarding_completed" in fields and patch.onboarding_completed is not None:
        user.onboarding_completed = bool(patch.onboarding_completed)
    if "target_cities" in fields and patch.target_cities is not None:
        user.target_cities = patch.target_cities
    if "target_categories" in fields and patch.target_categories is not None:
        user.target_categories = patch.target_categories
    if "target_job_types" in fields and patch.target_job_types is not None:
        deduped_types: list[str] = []
        for raw_jt in patch.target_job_types:
            cleaned_jt = str(raw_jt).strip()
            if cleaned_jt and cleaned_jt not in deduped_types:
                deduped_types.append(cleaned_jt)
        user.target_job_types = deduped_types
    if "available_months" in fields:
        user.available_months = patch.available_months
    if "expected_salary_min" in fields:
        user.expected_salary_min = patch.expected_salary_min
    if "contact_name" in fields:
        user.contact_name = (patch.contact_name or "").strip() or None
    if "contact_email" in fields:
        user.contact_email = (patch.contact_email or "").strip() or None
    if "contact_phone" in fields:
        user.contact_phone = (patch.contact_phone or "").strip() or None


@router.patch("", response_model=UserProfileResponse)
async def update_profile(
    patch: UserProfilePatchRequest,
    user: UserProfile = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> UserProfileResponse:
    _apply_profile_patch(user, patch)
    await db.commit()
    if hasattr(db, "refresh"):
        await db.refresh(user)
    role = await resolve_profile_role(db, user, settings)
    return _to_profile_response(user, settings, role=role)


@router.post("/onboarding/complete", response_model=UserProfileResponse)
async def complete_onboarding(
    patch: UserProfilePatchRequest | None = None,
    user: UserProfile = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> UserProfileResponse:
    if patch is not None:
        _apply_profile_patch(user, patch)
    user.onboarding_completed = True
    await db.commit()
    if hasattr(db, "refresh"):
        await db.refresh(user)
    role = await resolve_profile_role(db, user, settings)
    return _to_profile_response(user, settings, role=role)
