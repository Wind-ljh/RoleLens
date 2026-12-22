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
    InterviewQuestionCreateRequest,
    InterviewQuestionCreateResponse,
)
from backend.app.services.company_service import (
    create_interview_question,
    get_company_detail,
)

router = APIRouter(prefix="/api/companies", tags=["companies"])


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
