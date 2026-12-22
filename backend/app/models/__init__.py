"""Export all core SQLAlchemy models so Alembic metadata discovers them cleanly."""

from backend.app.core.database import Base
from backend.app.models.community import CompanyInterviewQuestion, ProductFeedback
from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobSourceLink,
    JobVersion,
    SourceCheckpoint,
)
from backend.app.models.recommendation import RecommendationImpression, UserFeedback
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.session import SearchSession
from backend.app.models.skill import JobSkill, Skill
from backend.app.models.trace import LLMTraceLog
from backend.app.models.user import (
    AuthRateLimit,
    EmailVerificationCode,
    User,
    UserProfile,
    UserRefreshToken,
)

__all__ = [
    "AuthRateLimit",
    "Base",
    "CompanyInterviewQuestion",
    "EmailVerificationCode",
    "Job",
    "JobEmbedding",
    "JobSkill",
    "JobSource",
    "JobSourceLink",
    "JobVersion",
    "LLMTraceLog",
    "ProductFeedback",
    "RecommendationImpression",
    "Resume",
    "ResumeEmbedding",
    "SearchSession",
    "Skill",
    "SourceCheckpoint",
    "User",
    "UserFeedback",
    "UserProfile",
    "UserRefreshToken",
]
