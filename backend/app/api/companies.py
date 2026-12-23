"""FastAPI route for compliant company detail aggregation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import get_current_user
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.user import UserProfile
from backend.app.schemas.company import (
    CompanyDetailResponse,
    InterviewHubOverviewResponse,
    InterviewQuestionCreateRequest,
    InterviewQuestionCreateResponse,
    InterviewSearchResponse,
)
from backend.app.services.company_service import (
    create_interview_question,
    get_company_detail,
    get_interview_hub_overview,
    search_interview_hub,
)

router = APIRouter(prefix="/api/companies", tags=["companies"])


@router.get("/interviews/overview", response_model=InterviewHubOverviewResponse)
async def interview_hub_overview(
    db: AsyncSession = Depends(get_db_session),
) -> InterviewHubOverviewResponse:
    """Aggregate real in-DB statistics, recent alumni shares, and ranked company cards."""
    return await get_interview_hub_overview(db)


@router.get("/interviews/search", response_model=InterviewSearchResponse)
async def interview_hub_search(
    q: str = Query(..., min_length=1, max_length=100, description="Keyword to search"),
    db: AsyncSession = Depends(get_db_session),
) -> InterviewSearchResponse:
    """Search real in-DB questions and companies without fabricating dummy entities."""
    return await search_interview_hub(db, q)


@router.get("/detail", response_model=CompanyDetailResponse)
async def company_detail(
    name: str = Query(..., description="Company name to inspect"),
    db: AsyncSession = Depends(get_db_session),
) -> CompanyDetailResponse:
    cleaned = name.strip()
    if not cleaned:
        raise HTTPException(
            status_code=422,
            detail="Query parameter 'name' must not be empty or whitespace.",
        )
    return await get_company_detail(db, cleaned)


@router.post("/questions", response_model=InterviewQuestionCreateResponse)
async def submit_interview_question(
    req: InterviewQuestionCreateRequest,
    user: UserProfile = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> InterviewQuestionCreateResponse:
    return await create_interview_question(db, user, req, settings)
