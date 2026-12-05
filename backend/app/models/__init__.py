"""Export all 11 core SQLAlchemy models so Alembic metadata discovers them cleanly."""

from backend.app.core.database import Base
from backend.app.models.job import (
    Job,
    JobEmbedding,
    JobSource,
    JobSourceLink,
    JobVersion,
    SourceCheckpoint,
)
from backend.app.models.resume import Resume, ResumeEmbedding
from backend.app.models.skill import JobSkill, Skill
from backend.app.models.trace import LLMTraceLog

__all__ = [
    "Base",
    "Job",
    "JobEmbedding",
    "JobSkill",
    "JobSource",
    "JobSourceLink",
    "JobVersion",
    "LLMTraceLog",
    "Resume",
    "ResumeEmbedding",
    "Skill",
    "SourceCheckpoint",
]
