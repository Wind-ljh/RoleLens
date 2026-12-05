"""JobPilot FastAPI entrypoint (Stage 2 minimal closed-loop foundation)."""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.jobs import router as jobs_router
from backend.app.core.config import get_settings
from backend.app.core.database import get_db_session
from backend.app.schemas.job import HealthResponse

settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    description="JobPilot universal pre-proposal backend foundation.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(jobs_router)


@app.get("/health", response_model=HealthResponse, tags=["system"])
async def health_check(
    db: AsyncSession = Depends(get_db_session),
) -> HealthResponse:
    await db.execute(text("SELECT 1"))
    ext_row = (
        await db.execute(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
        )
    ).scalar_one()
    return HealthResponse(
        status="ok",
        database="connected",
        pgvector_enabled=bool(ext_row),
    )
