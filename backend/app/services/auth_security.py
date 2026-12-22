"""Email normalization, domain policy, PostgreSQL rate limiting, and token/code hashing."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request
from sqlalchemy import delete, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings
from backend.app.services.freshness import ensure_utc

if TYPE_CHECKING:
    from backend.app.models.user import EmailVerificationCode

EMAIL_FORMAT_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_AC_DOMAIN_RE = re.compile(r"\.ac\.[a-z]{2,}$")

ALLOWED_PERSONAL_DOMAINS: frozenset[str] = frozenset(
    {
        "qq.com",
        "163.com",
        "126.com",
        "foxmail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "gmail.com",
        "googlemail.com",
        "icloud.com",
        "sina.com",
        "aliyun.com",
    }
)

DISPOSABLE_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "tempmail.com",
        "temp-mail.org",
        "guerrillamail.com",
        "guerrillamail.org",
        "guerrillamail.net",
        "10minutemail.com",
        "10minutemail.net",
        "mailinator.com",
        "yopmail.com",
        "yopmail.fr",
        "snapmail.cc",
        "trashmail.com",
        "sharklasers.com",
        "dispostable.com",
        "getnada.com",
        "mohmal.com",
        "maildrop.cc",
        "fakeinbox.com",
        "throwawaymail.com",
        "mintemail.com",
        "linshiyouxiang.net",
        "bccto.me",
        "chacuo.net",
        "027168.com",
    }
)

DOMAIN_REJECT_MESSAGE = "暂仅支持常见个人邮箱及高校邮箱注册。"


def normalize_email(raw_email: str) -> str:
    """Canonicalize email to block `+tag` and Gmail dot-alias multi-account abuse."""
    cleaned = (raw_email or "").strip().lower()
    if "@" not in cleaned:
        return cleaned
    local, domain = cleaned.split("@", 1)
    # Strip `+` alias suffix
    local = local.split("+", 1)[0]
    if domain in {"gmail.com", "googlemail.com"}:
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def is_university_domain(domain: str) -> bool:
    """Check whether domain is an academic/university email domain."""
    d = domain.strip().lower()
    if d.endswith(".edu.cn") and len(d) > len(".edu.cn"):
        return True
    if d.endswith(".edu") and len(d) > len(".edu"):
        return True
    if _AC_DOMAIN_RE.search(d):
        return True
    return False


def _get_admin_domains(settings: Settings) -> set[str]:
    domains: set[str] = set()
    for email in settings.get_admin_email_set():
        if "@" in email:
            domains.add(email.split("@", 1)[1].strip().lower())
    return domains


def validate_allowed_email_domain(raw_email: str, settings: Settings) -> tuple[str, str]:
    """Validate format, block disposable domains, enforce whitelist, return `(cleaned, canonical)`."""
    cleaned = (raw_email or "").strip().lower()
    if not EMAIL_FORMAT_RE.match(cleaned):
        raise HTTPException(status_code=422, detail="请输入有效的邮箱地址。")

    local, domain = cleaned.split("@", 1)
    if not local or not domain:
        raise HTTPException(status_code=422, detail="请输入有效的邮箱地址。")

    canonical = normalize_email(cleaned)
    canonical_local, canonical_domain = canonical.split("@", 1)
    if not canonical_local or not canonical_domain:
        raise HTTPException(status_code=422, detail="请输入有效的邮箱地址。")

    if domain in DISPOSABLE_EMAIL_DOMAINS or canonical_domain in DISPOSABLE_EMAIL_DOMAINS:
        raise HTTPException(status_code=422, detail=DOMAIN_REJECT_MESSAGE)

    admin_domains = _get_admin_domains(settings)
    is_allowed = (
        domain in ALLOWED_PERSONAL_DOMAINS
        or canonical_domain in ALLOWED_PERSONAL_DOMAINS
        or domain in admin_domains
        or is_university_domain(domain)
    )
    if not is_allowed:
        raise HTTPException(status_code=422, detail=DOMAIN_REJECT_MESSAGE)

    return cleaned, canonical


def extract_client_ip(request: Request) -> str:
    """Safely resolve client IP from trusted proxy headers or socket host."""
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip[:64]
    forwarded = (request.headers.get("x-forwarded-for") or "").strip()
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first[:64]
    if request.client and request.client.host:
        return str(request.client.host)[:64]
    return "127.0.0.1"


def extract_device_info(request: Request) -> str:
    """Return a concise User-Agent summary for refresh token auditing."""
    ua = (request.headers.get("user-agent") or "").strip()
    return ua[:255] if ua else "unknown"


def generate_verification_code() -> str:
    """Generate a cryptographically random 6-digit verification code."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_verification_code(code: str, record_id: uuid.UUID, secret: str) -> str:
    """HMAC-SHA256 hash of a verification code scoped to its record ID."""
    payload = f"{record_id}:{code}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def generate_refresh_token() -> str:
    """Generate a cryptographically random opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str, secret: str) -> str:
    """HMAC-SHA256 hash of a refresh token for database storage."""
    return hmac.new(
        secret.encode("utf-8"),
        raw_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


async def cleanup_old_rate_limits(
    db: AsyncSession,
    *,
    now_utc: datetime,
    retention_hours: int = 2,
) -> None:
    """Opportunistically delete expired rows from `auth_rate_limits`."""
    from backend.app.models.user import AuthRateLimit

    cutoff = now_utc - timedelta(hours=retention_hours)
    await db.execute(delete(AuthRateLimit).where(AuthRateLimit.created_at < cutoff))


async def enforce_ip_rate_limit(
    db: AsyncSession,
    *,
    ip: str,
    action: str,
    window_seconds: int,
    max_requests: int,
    detail: str,
    now_utc: datetime | None = None,
) -> None:
    """Enforce PostgreSQL-backed sliding-window IP rate limit without Redis."""
    from backend.app.models.user import AuthRateLimit

    now = now_utc or datetime.now(timezone.utc)
    await cleanup_old_rate_limits(db, now_utc=now)
    window_start = now - timedelta(seconds=window_seconds)
    count = int(
        (
            await db.execute(
                select(func.count(AuthRateLimit.id)).where(
                    AuthRateLimit.ip == ip,
                    AuthRateLimit.action == action,
                    AuthRateLimit.created_at >= window_start,
                )
            )
        ).scalar_one()
        or 0
    )
    if count >= max_requests:
        raise HTTPException(status_code=429, detail=detail)


async def enforce_email_send_cooldown(
    db: AsyncSession,
    *,
    canonical_email: str,
    cooldown_seconds: int = 60,
    now_utc: datetime | None = None,
) -> None:
    """Ensure the same canonical email waits at least `cooldown_seconds` between sends."""
    from backend.app.models.user import EmailVerificationCode

    now = now_utc or datetime.now(timezone.utc)
    latest = (
        await db.execute(
            select(EmailVerificationCode)
            .where(EmailVerificationCode.canonical_email == canonical_email)
            .order_by(desc(EmailVerificationCode.created_at))
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return
    created = ensure_utc(latest.created_at)
    if created is None:
        return
    elapsed = (now - created).total_seconds()
    if elapsed < cooldown_seconds:
        remaining = max(1, int(math.ceil(cooldown_seconds - elapsed)))
        raise HTTPException(
            status_code=429,
            detail=f"验证码发送过于频繁，请 {remaining} 秒后再试。",
        )


async def verify_email_code(
    db: AsyncSession,
    *,
    canonical_email: str,
    purpose: str,
    raw_code: str,
    settings: Settings,
    now_utc: datetime | None = None,
) -> EmailVerificationCode:
    """Verify a 6-digit code atomically with expiry (5m) and max-attempt (5) enforcement."""
    from backend.app.models.user import EmailVerificationCode

    now = now_utc or datetime.now(timezone.utc)
    cleaned_code = (raw_code or "").strip()
    if not cleaned_code.isdigit() or len(cleaned_code) != 6:
        raise HTTPException(status_code=400, detail="请输入 6 位数字验证码。")

    record = (
        await db.execute(
            select(EmailVerificationCode)
            .where(
                EmailVerificationCode.canonical_email == canonical_email,
                EmailVerificationCode.purpose == purpose,
                EmailVerificationCode.used_at.is_(None),
            )
            .order_by(desc(EmailVerificationCode.created_at))
            .limit(1)
        )
    ).scalar_one_or_none()

    if record is None:
        raise HTTPException(status_code=400, detail="验证码无效或已使用，请重新获取。")

    expires = ensure_utc(record.expires_at)
    if expires is None or expires <= now:
        record.used_at = now
        await db.commit()
        raise HTTPException(status_code=400, detail="验证码已过期，请重新获取。")

    if int(record.attempts or 0) >= int(record.max_attempts or 5):
        record.used_at = now
        await db.commit()
        raise HTTPException(status_code=400, detail="验证码错误次数已达上限，请重新获取。")

    expected_hash = record.code_hash
    actual_hash = hash_verification_code(
        cleaned_code, record.id, settings.jwt_secret_key
    )
    if not hmac.compare_digest(actual_hash, expected_hash):
        record.attempts = int(record.attempts or 0) + 1
        remaining = max(0, int(record.max_attempts or 5) - record.attempts)
        if remaining == 0:
            record.used_at = now
            await db.commit()
            raise HTTPException(
                status_code=400, detail="验证码已连续输错 5 次并作废，请重新获取。"
            )
        await db.commit()
        raise HTTPException(
            status_code=400,
            detail=f"验证码不正确，还可尝试 {remaining} 次。",
        )

    record.used_at = now
    return record
