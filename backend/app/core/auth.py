"""JWT authentication, scrypt password hashing, & atomic QuotaChecker dependencies."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

import jwt
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.user import User, UserProfile, UserRefreshToken
from backend.app.services.auth_security import (
    generate_refresh_token,
    hash_refresh_token,
    normalize_email,
)

REFRESH_COOKIE_NAME = "jp_refresh_token"
REFRESH_COOKIE_PATH = "/api/auth"

ASIA_SHANGHAI_TZ = timezone(timedelta(hours=8))
DEMO_USERNAME = "demo_student"
DEMO_EMAIL = "demo@jobpilot.edu.cn"
DEMO_PASSWORD = "Demo123456"
DEMO_NICKNAME = "演示同学"
DEMO_USER_UUID = uuid.UUID("d3e0a000-0000-4000-8000-000000000001")


@dataclass(frozen=True)
class QuotaChargeResult:
    """Snapshot returned after an atomic quota consumption."""

    credits: int
    free_daily_advanced_remaining: int
    used_free_daily_quota: bool
    daily_llm_calls: int
    daily_quota_limit: int
    free_daily_basic_remaining: int = 0
    free_daily_basic_limit: int = 20
    used_credit_rollover: bool = False
    is_unlimited: bool = False
    notice: str | None = None


def is_admin_email(email: str | None, settings: Settings) -> bool:
    """Check whether `email` matches the comma-separated `ADMIN_EMAILS` env var."""
    if not email:
        return False
    return email.strip().lower() in settings.get_admin_email_set()


def sync_user_admin_role(user: User, settings: Settings) -> bool:
    """Promote `user.role` to `'admin'` when email matches `ADMIN_EMAILS`."""
    if is_admin_email(user.email, settings) and user.role != "admin":
        user.role = "admin"
        return True
    return False


async def sync_admin_roles_on_startup(db: AsyncSession, settings: Settings) -> int:
    """Batch-promote existing `users` matching `ADMIN_EMAILS` to `'admin'` on startup."""
    admin_emails = settings.get_admin_email_set()
    if not admin_emails:
        return 0
    res = await db.execute(
        update(User)
        .where(
            func.lower(User.email).in_(admin_emails),
            User.role != "admin",
        )
        .values(role="admin")
    )
    updated = int(res.rowcount or 0)
    if updated > 0:
        await db.commit()
    return updated


async def resolve_profile_role(
    db: AsyncSession,
    profile: UserProfile,
    settings: Settings,
) -> Literal["user", "admin"]:
    """Resolve authoritative role (`'user' | 'admin'`) for a `UserProfile`."""
    if profile.user_id is not None:
        user_row = await db.get(User, profile.user_id)
        if user_row is not None:
            if sync_user_admin_role(user_row, settings):
                await db.commit()
            return "admin" if user_row.role == "admin" else "user"
    return "admin" if is_admin_email(profile.email, settings) else "user"


async def is_profile_admin(
    db: AsyncSession,
    profile: UserProfile,
    settings: Settings,
) -> bool:
    return (await resolve_profile_role(db, profile, settings)) == "admin"


def shanghai_today(now_utc: datetime | None = None) -> date:
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ASIA_SHANGHAI_TZ).date()


def hash_password(password: str, *, salt: str | None = None) -> str:
    """Hash password using stdlib `hashlib.scrypt` with random 16-byte salt."""
    salt_hex = salt or secrets.token_hex(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=bytes.fromhex(salt_hex),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    ).hex()
    return f"scrypt${salt_hex}${dk}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify scrypt (preferred) or legacy pbkdf2_sha256 password hash in constant time."""
    try:
        algo, salt_hex, expected_dk = stored_hash.split("$", 2)
    except ValueError:
        return False
    if algo == "scrypt":
        try:
            computed = hash_password(password, salt=salt_hex).split("$", 2)[2]
        except ValueError:
            return False
        return hmac.compare_digest(computed, expected_dk)
    if algo == "pbkdf2_sha256":
        computed = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt_hex.encode("utf-8"),
            120_000,
        ).hex()
        return hmac.compare_digest(computed, expected_dk)
    return False


def create_access_token(
    user_id: uuid.UUID,
    email: str,
    settings: Settings,
) -> tuple[str, int]:
    """Sign a short-lived JWT access token carrying `sub` (user UUID), `email`, `iat`, and `exp`."""
    expires_in = max(60, int(settings.access_token_expire_minutes) * 60)
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_in)).timestamp()),
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    return token, expires_in


def set_refresh_cookie(
    response: Response,
    raw_token: str,
    *,
    max_age_seconds: int,
    settings: Settings,
) -> None:
    """Attach the opaque refresh token as an `HttpOnly`, `SameSite=Lax` cookie."""
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        max_age=max_age_seconds,
        httponly=True,
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
        secure=bool(settings.auth_cookie_secure),
    )


def clear_refresh_cookie(response: Response, settings: Settings) -> None:
    """Clear the refresh token cookie cleanly across browsers."""
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        samesite="lax",
        secure=bool(settings.auth_cookie_secure),
    )


def issue_refresh_token_record(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    remember_me: bool,
    device_info: str,
    settings: Settings,
    now_utc: datetime | None = None,
) -> tuple[str, int]:
    """Create and stage a hashed `UserRefreshToken` row; return `(raw_token, max_age_seconds)`."""
    now = now_utc or datetime.now(timezone.utc)
    days = (
        max(1, int(settings.refresh_token_remember_days))
        if remember_me
        else max(1, int(settings.refresh_token_session_days))
    )
    max_age_seconds = days * 86400
    raw_token = generate_refresh_token()
    token_hash = hash_refresh_token(raw_token, settings.jwt_secret_key)
    db.add(
        UserRefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            device_info=(device_info or "unknown")[:255],
            expires_at=now + timedelta(seconds=max_age_seconds),
            created_at=now,
        )
    )
    return raw_token, max_age_seconds


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Validate JWT signature and expiration; raise HTTP 401 on any error."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=401,
            detail="登录状态已失效，请重新登录。",
        ) from exc
    if not isinstance(payload, dict) or not payload.get("sub"):
        raise HTTPException(
            status_code=401,
            detail="登录凭证无效，请重新登录。",
        )
    return payload


def refresh_daily_quota_if_needed(
    user: UserProfile,
    *,
    now_utc: datetime | None = None,
) -> bool:
    """Reset `daily_llm_calls` and `free_daily_advanced_used` when crossing Asia/Shanghai midnight."""
    today_sh = shanghai_today(now_utc)
    if user.daily_quota_reset_date != today_sh:
        user.daily_llm_calls = 0
        user.free_daily_advanced_used = 0
        user.daily_quota_reset_date = today_sh
        return True
    return False


def get_daily_limit_for_user(user: UserProfile, settings: Settings) -> int:
    if user.plan_tier == "free":
        return settings.free_daily_llm_quota
    return settings.paid_daily_llm_quota


def get_free_daily_advanced_remaining(user: UserProfile, settings: Settings) -> int:
    """Return today's remaining free advanced AI trials (0 or 1 by default)."""
    used = int(user.free_daily_advanced_used or 0)
    cap = max(0, int(settings.free_daily_advanced_quota))
    return max(0, cap - used)


def get_free_daily_basic_remaining(user: UserProfile, settings: Settings) -> int:
    """Return today's remaining free basic chat calls (0..daily_limit)."""
    limit = get_daily_limit_for_user(user, settings)
    used = int(user.daily_llm_calls or 0)
    return max(0, limit - used)


def build_quota_exceeded_detail(
    user: UserProfile,
    settings: Settings,
    *,
    required_credits: int,
    reason: str = "insufficient_credits",
) -> dict[str, Any]:
    """Build structured 429 error detail with friendly Chinese guidance."""
    daily_limit = get_daily_limit_for_user(user, settings)
    free_remaining = get_free_daily_advanced_remaining(user, settings)
    basic_remaining = get_free_daily_basic_remaining(user, settings)
    if reason == "daily_limit":
        message = (
            f"今日免费基础对话次数已用完（{user.daily_llm_calls}/{daily_limit}），且当前可用点数不足（剩余 {user.credits} 点）。"
            "可通过「分享真实面试题 +2 点」或「提交有效反馈 +5 点」获取点数，或等待明日 00:00（北京时间）刷新。"
        )
    else:
        message = (
            f"当前可用点数不足（剩余 {user.credits} 点，本次需要 {required_credits} 点）。"
            "可通过「分享真实面试题 +2 点」或「提交有效反馈 +5 点」获取更多点数，也可等待明日免费高级体验刷新。"
        )
    return {
        "code": "quota_exceeded",
        "error_code": "INSUFFICIENT_CREDITS",
        "reason": reason,
        "message": message,
        "credits": int(user.credits),
        "required_credits": int(required_credits),
        "free_daily_advanced_remaining": free_remaining,
        "daily_llm_calls": int(user.daily_llm_calls),
        "daily_quota_limit": daily_limit,
        "free_daily_basic_remaining": basic_remaining,
        "free_daily_basic_limit": daily_limit,
    }


async def _ensure_daily_reset_persisted(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    now_utc: datetime | None = None,
) -> UserProfile:
    """Reload user and atomically persist daily reset when crossing Asia/Shanghai midnight."""
    today_sh = shanghai_today(now_utc)
    await db.execute(
        update(UserProfile)
        .where(
            UserProfile.id == user_id,
            (UserProfile.daily_quota_reset_date.is_(None))
            | (UserProfile.daily_quota_reset_date != today_sh),
        )
        .values(
            daily_llm_calls=0,
            free_daily_advanced_used=0,
            daily_quota_reset_date=today_sh,
        )
    )
    await db.commit()
    user = await db.get(UserProfile, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="用户画像不存在，请重新登录。")
    if hasattr(db, "refresh"):
        await db.refresh(user)
    return user


async def preflight_copilot_quota(
    db: AsyncSession,
    user: UserProfile,
    settings: Settings,
    *,
    cost_credits: int,
    is_advanced: bool,
    count_daily_llm: bool = True,
    allow_credit_rollover: bool = False,
    now_utc: datetime | None = None,
) -> None:
    """Check quota availability WITHOUT deducting (zero charge on upstream failure).

    When `allow_credit_rollover=True` and daily free basic quota (`daily_limit`) is exhausted:
    - Free basic calls (`cost_credits == 0`) seamlessly roll over to 1 credit if `credits >= 1`.
    - Advanced calls with free daily trial remaining still use the free trial.
    - Paid calls (`cost_credits > 0`) still proceed as long as `credits >= cost_credits`.
    - Only raises HTTP 429 when both free quota AND credits are insufficient.
    """
    if await is_profile_admin(db, user, settings):
        return

    if refresh_daily_quota_if_needed(user, now_utc=now_utc):
        await db.commit()

    daily_limit = get_daily_limit_for_user(user, settings)
    daily_exhausted = count_daily_llm and int(user.daily_llm_calls or 0) >= daily_limit
    free_remaining = get_free_daily_advanced_remaining(user, settings)

    if daily_exhausted and not allow_credit_rollover:
        raise HTTPException(
            status_code=429,
            detail=build_quota_exceeded_detail(
                user, settings, required_credits=cost_credits, reason="daily_limit"
            ),
        )

    if is_advanced and free_remaining >= 1:
        return

    effective_cost = (
        max(1, cost_credits) if (daily_exhausted and allow_credit_rollover) else cost_credits
    )
    if int(user.credits or 0) < effective_cost:
        reason = (
            "daily_limit"
            if (daily_exhausted and cost_credits == 0)
            else "insufficient_credits"
        )
        raise HTTPException(
            status_code=429,
            detail=build_quota_exceeded_detail(
                user,
                settings,
                required_credits=effective_cost,
                reason=reason,
            ),
        )


async def consume_copilot_quota_atomic(
    db: AsyncSession,
    user_id: uuid.UUID,
    settings: Settings,
    *,
    cost_credits: int,
    is_advanced: bool,
    count_daily_llm: bool = True,
    allow_credit_rollover: bool = False,
    now_utc: datetime | None = None,
) -> QuotaChargeResult:
    """Atomically deduct quota with priority: admin bypass -> free daily trial -> free basic quota -> credits rollover."""
    existing_profile = await db.get(UserProfile, user_id)
    if existing_profile is None:
        raise HTTPException(status_code=401, detail="用户画像不存在，请重新登录。")
    if await is_profile_admin(db, existing_profile, settings):
        daily_limit_admin = get_daily_limit_for_user(existing_profile, settings)
        return QuotaChargeResult(
            credits=int(existing_profile.credits),
            free_daily_advanced_remaining=max(1, int(settings.free_daily_advanced_quota)),
            used_free_daily_quota=False,
            daily_llm_calls=int(existing_profile.daily_llm_calls),
            daily_quota_limit=daily_limit_admin,
            free_daily_basic_remaining=daily_limit_admin,
            free_daily_basic_limit=daily_limit_admin,
            used_credit_rollover=False,
            is_unlimited=True,
            notice=None,
        )

    user = await _ensure_daily_reset_persisted(db, user_id, now_utc=now_utc)
    daily_limit = get_daily_limit_for_user(user, settings)
    free_cap = max(0, int(settings.free_daily_advanced_quota))

    def _snapshot(
        updated: UserProfile,
        *,
        used_free_adv: bool,
        used_rollover: bool = False,
        notice: str | None = None,
    ) -> QuotaChargeResult:
        return QuotaChargeResult(
            credits=int(updated.credits),
            free_daily_advanced_remaining=get_free_daily_advanced_remaining(
                updated, settings
            ),
            used_free_daily_quota=used_free_adv,
            daily_llm_calls=int(updated.daily_llm_calls),
            daily_quota_limit=daily_limit,
            free_daily_basic_remaining=get_free_daily_basic_remaining(
                updated, settings
            ),
            free_daily_basic_limit=daily_limit,
            used_credit_rollover=used_rollover,
            notice=notice,
        )

    # 1. Free daily advanced trial (1/1 per day)
    if is_advanced and free_cap > 0:
        conds = [
            UserProfile.id == user_id,
            UserProfile.free_daily_advanced_used < free_cap,
        ]
        values: dict[str, Any] = {
            "free_daily_advanced_used": UserProfile.free_daily_advanced_used + 1,
        }
        if count_daily_llm:
            if not allow_credit_rollover:
                conds.append(UserProfile.daily_llm_calls < daily_limit)
            values["daily_llm_calls"] = UserProfile.daily_llm_calls + 1

        res = await db.execute(update(UserProfile).where(*conds).values(**values))
        if (res.rowcount or 0) == 1:
            await db.commit()
            updated = await db.get(UserProfile, user_id)
            assert updated is not None
            if hasattr(db, "refresh"):
                await db.refresh(updated)
            return _snapshot(updated, used_free_adv=True)

    # 2. Explicitly priced credit call (e.g. mock_interview round 1 = 1pt, advanced fallback = 1-2pts)
    if cost_credits > 0:
        conds = [
            UserProfile.id == user_id,
            UserProfile.credits >= cost_credits,
        ]
        values = {"credits": UserProfile.credits - cost_credits}
        if count_daily_llm:
            if not allow_credit_rollover:
                conds.append(UserProfile.daily_llm_calls < daily_limit)
            values["daily_llm_calls"] = UserProfile.daily_llm_calls + 1

        res = await db.execute(update(UserProfile).where(*conds).values(**values))
        if (res.rowcount or 0) != 1:
            await db.rollback()
            fresh = await db.get(UserProfile, user_id)
            if fresh is None:
                raise HTTPException(status_code=401, detail="用户画像不存在，请重新登录。")
            reason = (
                "daily_limit"
                if (
                    count_daily_llm
                    and not allow_credit_rollover
                    and int(fresh.daily_llm_calls or 0) >= daily_limit
                )
                else "insufficient_credits"
            )
            raise HTTPException(
                status_code=429,
                detail=build_quota_exceeded_detail(
                    fresh, settings, required_credits=cost_credits, reason=reason
                ),
            )
        await db.commit()
        updated = await db.get(UserProfile, user_id)
        assert updated is not None
        if hasattr(db, "refresh"):
            await db.refresh(updated)
        return _snapshot(updated, used_free_adv=False)

    # 3. Free basic chat call (`cost_credits == 0`, `count_daily_llm == True`)
    if count_daily_llm:
        res = await db.execute(
            update(UserProfile)
            .where(
                UserProfile.id == user_id,
                UserProfile.daily_llm_calls < daily_limit,
            )
            .values(daily_llm_calls=UserProfile.daily_llm_calls + 1)
        )
        if (res.rowcount or 0) == 1:
            await db.commit()
            updated = await db.get(UserProfile, user_id)
            assert updated is not None
            if hasattr(db, "refresh"):
                await db.refresh(updated)
            return _snapshot(updated, used_free_adv=False)

        # Daily free basic calls exhausted: seamlessly roll over to 1 credit if enabled & available
        if allow_credit_rollover:
            roll_res = await db.execute(
                update(UserProfile)
                .where(
                    UserProfile.id == user_id,
                    UserProfile.credits >= 1,
                )
                .values(
                    credits=UserProfile.credits - 1,
                    daily_llm_calls=UserProfile.daily_llm_calls + 1,
                )
            )
            if (roll_res.rowcount or 0) == 1:
                await db.commit()
                updated = await db.get(UserProfile, user_id)
                assert updated is not None
                if hasattr(db, "refresh"):
                    await db.refresh(updated)
                return _snapshot(
                    updated,
                    used_free_adv=False,
                    used_rollover=True,
                    notice=f"今日 {daily_limit} 次免费基础对话已用完，本次消耗 1 点继续为你服务。",
                )

        await db.rollback()
        fresh = await db.get(UserProfile, user_id)
        if fresh is None:
            raise HTTPException(status_code=401, detail="用户画像不存在，请重新登录。")
        raise HTTPException(
            status_code=429,
            detail=build_quota_exceeded_detail(
                fresh,
                settings,
                required_credits=(1 if allow_credit_rollover else 0),
                reason="daily_limit",
            ),
        )

    # 4. Zero-cost non-counted follow-up (e.g., mock_interview rounds 2 & 3)
    updated = await db.get(UserProfile, user_id)
    assert updated is not None
    if hasattr(db, "refresh"):
        await db.refresh(updated)
    return _snapshot(updated, used_free_adv=False)


async def ensure_demo_account(db: AsyncSession) -> tuple[User, UserProfile]:
    """Idempotently ensure the default demo account and linked profile exist."""
    demo_user = (
        await db.execute(select(User).where(User.email == DEMO_EMAIL))
    ).scalar_one_or_none()
    if demo_user is None:
        demo_user = User(
            id=DEMO_USER_UUID,
            email=DEMO_EMAIL,
            canonical_email=normalize_email(DEMO_EMAIL),
            email_verified=True,
            password_hash=await asyncio.to_thread(hash_password, DEMO_PASSWORD),
            nickname=DEMO_NICKNAME,
        )
        db.add(demo_user)
        await db.flush()

    profile = (
        await db.execute(
            select(UserProfile).where(UserProfile.user_id == demo_user.id)
        )
    ).scalar_one_or_none()
    if profile is None:
        profile = (
            await db.execute(
                select(UserProfile).where(UserProfile.username == DEMO_USERNAME)
            )
        ).scalar_one_or_none()
        if profile is not None:
            profile.user_id = demo_user.id
            if not profile.email:
                profile.email = DEMO_EMAIL
        else:
            profile = UserProfile(
                id=demo_user.id,
                user_id=demo_user.id,
                username=DEMO_USERNAME,
                email=DEMO_EMAIL,
                onboarding_completed=False,
                education_level="本科",
                graduation_cohort="2027",
                target_cities=[],
                target_categories=[],
                target_job_types=[],
                plan_tier="free",
                credits=10,
                daily_llm_calls=0,
                free_daily_advanced_used=0,
                daily_quota_reset_date=shanghai_today(),
            )
            db.add(profile)
    await db.commit()
    return demo_user, profile


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = (request.headers.get("authorization") or "").strip()
    if not auth_header:
        return None
    parts = auth_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="登录凭证格式不正确，请重新登录。")
    return parts[1].strip()


async def _resolve_profile_from_token(
    token: str,
    db: AsyncSession,
    settings: Settings,
) -> tuple[User, UserProfile]:
    payload = decode_access_token(token, settings)
    try:
        uid = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="登录凭证无效，请重新登录。") from exc

    user_row = await db.get(User, uid)
    if user_row is None:
        raise HTTPException(status_code=401, detail="账号不存在或已注销，请重新登录。")

    profile = (
        await db.execute(select(UserProfile).where(UserProfile.user_id == uid))
    ).scalar_one_or_none()
    if profile is None:
        profile = await db.get(UserProfile, uid)
    if profile is None:
        raise HTTPException(status_code=401, detail="用户画像缺失，请重新登录。")

    if sync_user_admin_role(user_row, settings):
        await db.commit()
    if refresh_daily_quota_if_needed(profile):
        await db.commit()
    return user_row, profile


async def get_current_user_strict(
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> tuple[User, UserProfile]:
    """Strictly require a valid `Authorization: Bearer <token>` header (no fallback)."""
    token = _extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="请先登录后再访问。")
    return await _resolve_profile_from_token(token, db, settings)


async def require_admin(
    auth_pair: tuple[User, UserProfile] = Depends(get_current_user_strict),
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> tuple[User, UserProfile]:
    """Strictly require an authenticated admin user (`role == 'admin'`); else 403."""
    user_row, profile = auth_pair
    if sync_user_admin_role(user_row, settings):
        await db.commit()
    if user_row.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可访问此功能。")
    return user_row, profile


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> UserProfile:
    """Resolve authenticated `UserProfile`.

    1. `Authorization: Bearer <jwt>` -> strictly validated (401 on any failure).
    2. `X-User-Id` -> legacy offline test header (401 if invalid/missing).
    3. No auth header -> allowed only in non-production when `allow_demo_fallback=True`.
    """
    token = _extract_bearer_token(request)
    if token is not None:
        _, profile = await _resolve_profile_from_token(token, db, settings)
        return profile

    header_uid = (request.headers.get("x-user-id") or "").strip()
    if header_uid:
        try:
            uid = uuid.UUID(header_uid)
        except ValueError as exc:
            raise HTTPException(
                status_code=401, detail="Invalid X-User-Id UUID header."
            ) from exc
        user = await db.get(UserProfile, uid)
        if user is None:
            user = (
                await db.execute(select(UserProfile).where(UserProfile.user_id == uid))
            ).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=401, detail="User profile not found.")
        if refresh_daily_quota_if_needed(user):
            await db.commit()
        return user

    if settings.app_env == "production" or not settings.allow_demo_fallback:
        raise HTTPException(status_code=401, detail="请先登录后再访问。")

    _, demo_profile = await ensure_demo_account(db)
    if refresh_daily_quota_if_needed(demo_profile):
        await db.commit()
    return demo_profile


class QuotaChecker:
    """Reusable FastAPI Dependency enforcing atomic daily LLM cap & credit balance."""

    def __init__(
        self,
        *,
        cost_credits: int = 1,
        count_daily_llm: bool = True,
        consume_on_pass: bool = True,
        allow_free_daily_advanced: bool = False,
    ) -> None:
        self.cost_credits = cost_credits
        self.count_daily_llm = count_daily_llm
        self.consume_on_pass = consume_on_pass
        self.allow_free_daily_advanced = allow_free_daily_advanced

    async def __call__(
        self,
        user: UserProfile = Depends(get_current_user),
        settings: Settings = Depends(get_settings),
        db: AsyncSession = Depends(get_db_session),
    ) -> UserProfile:
        await preflight_copilot_quota(
            db,
            user,
            settings,
            cost_credits=self.cost_credits,
            is_advanced=self.allow_free_daily_advanced,
            count_daily_llm=self.count_daily_llm,
        )

        if self.consume_on_pass:
            await consume_copilot_quota_atomic(
                db,
                user.id,
                settings,
                cost_credits=self.cost_credits,
                is_advanced=self.allow_free_daily_advanced,
                count_daily_llm=self.count_daily_llm,
            )
            if hasattr(db, "refresh"):
                await db.refresh(user)
            else:
                fresh = await db.get(UserProfile, user.id)
                if fresh is not None:
                    user = fresh

        return user
