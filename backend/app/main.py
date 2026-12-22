"""职镜 RoleLens FastAPI entrypoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.admin import router as admin_router
from backend.app.api.analytics import router as analytics_router
from backend.app.api.auth import router as auth_router
from backend.app.api.companies import router as companies_router
from backend.app.api.copilot import router as copilot_router
from backend.app.api.internal_ingest import router as internal_ingest_router
from backend.app.api.jobs import router as jobs_router
from backend.app.api.meta import router as meta_router
from backend.app.api.profile import router as profile_router
from backend.app.api.recommendations import router as recommendations_router
from backend.app.api.resumes import router as resumes_router
from backend.app.api.support_feedback import router as support_feedback_router
from backend.app.core.auth import sync_admin_roles_on_startup
from backend.app.core.config import get_settings
from backend.app.core.database import AsyncSessionLocal, get_db_session
from backend.app.schemas.job import HealthResponse

logger = logging.getLogger("jobpilot.main")
settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Best-effort startup sync promoting `ADMIN_EMAILS` accounts to `role='admin'`."""
    try:
        async with AsyncSessionLocal() as session:
            promoted = await sync_admin_roles_on_startup(session, get_settings())
            if promoted > 0:
                logger.info("Promoted %d user(s) to admin from ADMIN_EMAILS.", promoted)
    except Exception:
        logger.debug("Skipped startup admin role sync (DB not ready or offline).")
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    description="职镜 RoleLens — 照见简历与岗位的真实匹配",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(analytics_router)
app.include_router(jobs_router)
app.include_router(internal_ingest_router)
app.include_router(resumes_router)
app.include_router(profile_router)
app.include_router(recommendations_router)
app.include_router(meta_router)
app.include_router(companies_router)
app.include_router(copilot_router)
app.include_router(support_feedback_router)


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
