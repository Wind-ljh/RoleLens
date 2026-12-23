"""Auth API: SMTP email codes, anti-abuse limits, & dual-token remember-me rotation (Phase 5C/5J)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    DEMO_EMAIL,
    REFRESH_COOKIE_NAME,
    clear_refresh_cookie,
    create_access_token,
    ensure_demo_account,
    get_current_user_strict,
    get_daily_limit_for_user,
    get_free_daily_advanced_remaining,
    get_free_daily_basic_remaining,
    hash_password,
    is_admin_email,
    issue_refresh_token_record,
    refresh_daily_quota_if_needed,
    set_refresh_cookie,
    shanghai_today,
    sync_user_admin_role,
    verify_password,
)
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import get_db_session
from backend.app.models.user import (
    AuthRateLimit,
    EmailVerificationCode,
    User,
    UserProfile,
    UserRefreshToken,
)
from backend.app.schemas.auth import (
    AuthMeResponse,
    AuthTokenResponse,
    LoginCodeRequest,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    ResetPasswordRequest,
    SendCodeRequest,
    SendCodeResponse,
)
from backend.app.services.auth_security import (
    EMAIL_FORMAT_RE,
    enforce_email_send_cooldown,
    enforce_ip_rate_limit,
    extract_client_ip,
    extract_device_info,
    generate_verification_code,
    hash_refresh_token,
    hash_verification_code,
    normalize_email,
    validate_allowed_email_domain,
    verify_email_code,
)
from backend.app.services.email_service import (
    EmailDeliveryError,
    EmailSender,
    get_email_sender,
)
from backend.app.services.freshness import ensure_utc

router = APIRouter(prefix="/api/auth", tags=["auth"])

SEND_CODE_COOLDOWN_SECONDS = 60
CODE_EXPIRE_SECONDS = 300
SEND_CODE_IP_WINDOW_SECONDS = 600  # 10 minutes
SEND_CODE_IP_MAX_REQUESTS = 5
REGISTER_IP_WINDOW_SECONDS = 3600  # 1 hour
REGISTER_IP_MAX_REQUESTS = 8


def _to_auth_me(user: User, profile: UserProfile, settings: Settings) -> AuthMeResponse:
    role = "admin" if user.role == "admin" else "user"
    return AuthMeResponse(
        id=profile.id,
        email=user.email,
        nickname=user.nickname,
        email_verified=bool(user.email_verified),
        onboarding_completed=bool(profile.onboarding_completed),
        role=role,
        is_unlimited=(role == "admin"),
        plan_tier=profile.plan_tier,
        credits=int(profile.credits),
        free_daily_advanced_remaining=get_free_daily_advanced_remaining(profile, settings),
        daily_llm_calls=int(profile.daily_llm_calls),
        daily_quota_limit=get_daily_limit_for_user(profile, settings),
        free_daily_basic_remaining=get_free_daily_basic_remaining(profile, settings),
        free_daily_basic_limit=get_daily_limit_for_user(profile, settings),
        education_level=profile.education_level,
        graduation_cohort=profile.graduation_cohort,
        target_cities=list(profile.target_cities or []),
        target_categories=list(profile.target_categories or []),
        target_job_types=list(profile.target_job_types or []),
        available_months=profile.available_months,
        expected_salary_min=profile.expected_salary_min,
        contact_name=profile.contact_name,
        contact_email=profile.contact_email,
        contact_phone=profile.contact_phone,
    )


async def _find_or_create_profile(
    db: AsyncSession,
    user: User,
) -> UserProfile:
    profile = (
        await db.execute(select(UserProfile).where(UserProfile.user_id == user.id))
    ).scalar_one_or_none()
    if profile is None:
        profile = await db.get(UserProfile, user.id)
    if profile is None:
        profile = UserProfile(
            id=user.id,
            user_id=user.id,
            email=user.email,
            username=f"u_{user.id.hex[:20]}",
            onboarding_completed=False,
            target_cities=[],
            target_categories=[],
            target_job_types=[],
            plan_tier="free",
            credits=int(get_settings().initial_user_credits),
            daily_llm_calls=0,
            free_daily_advanced_used=0,
            daily_quota_reset_date=shanghai_today(),
        )
        db.add(profile)
    else:
        refresh_daily_quota_if_needed(profile)
    return profile


@router.post("/send-code", response_model=SendCodeResponse)
async def send_verification_code(
    req: SendCodeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    email_sender: EmailSender = Depends(get_email_sender),
) -> SendCodeResponse:
    cleaned_email, canonical_email = validate_allowed_email_domain(req.email, settings)
    now_utc = datetime.now(timezone.utc)
    ip = extract_client_ip(request)

    existing_user = (
        await db.execute(
            select(User).where(
                or_(
                    User.canonical_email == canonical_email,
                    User.email == cleaned_email,
                )
            )
        )
    ).scalar_one_or_none()

    if req.purpose == "register" and existing_user is not None:
        raise HTTPException(status_code=409, detail="该邮箱已注册，请直接登录。")
    if req.purpose in {"login", "reset_password"} and existing_user is None:
        raise HTTPException(status_code=404, detail="未找到该邮箱对应的账号，请先注册。")

    await enforce_ip_rate_limit(
        db,
        ip=ip,
        action="send_code",
        window_seconds=SEND_CODE_IP_WINDOW_SECONDS,
        max_requests=SEND_CODE_IP_MAX_REQUESTS,
        detail="当前网络发送验证码过于频繁，请 10 分钟后再试。",
        now_utc=now_utc,
    )
    await enforce_email_send_cooldown(
        db,
        canonical_email=canonical_email,
        cooldown_seconds=SEND_CODE_COOLDOWN_SECONDS,
        now_utc=now_utc,
    )

    code_id = uuid.uuid4()
    plain_code = generate_verification_code()

    # Deliver email BEFORE writing cooldown/rate-limit records so failed SMTP never locks user out.
    try:
        await email_sender.send_verification_code(
            to_email=cleaned_email,
            code=plain_code,
            purpose=req.purpose,
            expires_minutes=CODE_EXPIRE_SECONDS // 60,
        )
    except EmailDeliveryError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error during verification code delivery: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="邮件发信超时或服务异常，请稍后重试。") from exc

    # Invalidate any prior unused codes for the same email & purpose
    await db.execute(
        update(EmailVerificationCode)
        .where(
            EmailVerificationCode.canonical_email == canonical_email,
            EmailVerificationCode.purpose == req.purpose,
            EmailVerificationCode.used_at.is_(None),
        )
        .values(used_at=now_utc)
    )
    db.add(
        EmailVerificationCode(
            id=code_id,
            email=cleaned_email,
            canonical_email=canonical_email,
            purpose=req.purpose,
            code_hash=hash_verification_code(plain_code, code_id, settings.jwt_secret_key),
            expires_at=now_utc + timedelta(seconds=CODE_EXPIRE_SECONDS),
            attempts=0,
            max_attempts=5,
            request_ip=ip,
            created_at=now_utc,
        )
    )
    db.add(AuthRateLimit(ip=ip, action="send_code", created_at=now_utc))
    await db.commit()

    return SendCodeResponse(
        message="验证码已发送，请查收邮箱（5 分钟内有效）。",
        cooldown_seconds=SEND_CODE_COOLDOWN_SECONDS,
        expires_in_seconds=CODE_EXPIRE_SECONDS,
    )


@router.post("/register", response_model=AuthTokenResponse)
async def register(
    req: RegisterRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthTokenResponse:
    cleaned_email, canonical_email = validate_allowed_email_domain(req.email, settings)
    now_utc = datetime.now(timezone.utc)
    ip = extract_client_ip(request)

    await enforce_ip_rate_limit(
        db,
        ip=ip,
        action="register",
        window_seconds=REGISTER_IP_WINDOW_SECONDS,
        max_requests=REGISTER_IP_MAX_REQUESTS,
        detail="当前网络 1 小时内注册次数已达上限，请稍后再试。",
        now_utc=now_utc,
    )

    existing_user = (
        await db.execute(
            select(User).where(
                or_(
                    User.canonical_email == canonical_email,
                    User.email == cleaned_email,
                )
            )
        )
    ).scalar_one_or_none()
    existing_profile = (
        await db.execute(select(UserProfile).where(UserProfile.email == cleaned_email))
    ).scalar_one_or_none()
    if existing_user is not None or existing_profile is not None:
        raise HTTPException(status_code=409, detail="该邮箱已注册，请直接登录。")

    await verify_email_code(
        db,
        canonical_email=canonical_email,
        purpose="register",
        raw_code=req.code,
        settings=settings,
        now_utc=now_utc,
    )

    nickname = (req.nickname or "").strip() or cleaned_email.split("@", 1)[0]
    uid = uuid.uuid4()
    new_user = User(
        id=uid,
        email=cleaned_email,
        canonical_email=canonical_email,
        email_verified=True,
        password_hash=await asyncio.to_thread(hash_password, req.password),
        nickname=nickname[:120],
        role="admin" if is_admin_email(cleaned_email, settings) else "user",
    )
    new_profile = UserProfile(
        id=uid,
        user_id=uid,
        email=cleaned_email,
        username=f"u_{uid.hex[:20]}",
        onboarding_completed=False,
        target_cities=[],
        target_categories=[],
        target_job_types=[],
        plan_tier="free",
        credits=10,
        daily_llm_calls=0,
        free_daily_advanced_used=0,
        daily_quota_reset_date=shanghai_today(),
    )
    db.add(new_user)
    db.add(new_profile)
    db.add(AuthRateLimit(ip=ip, action="register", created_at=now_utc))
    raw_refresh, max_age = issue_refresh_token_record(
        db,
        user_id=uid,
        remember_me=req.remember_me,
        device_info=extract_device_info(request),
        settings=settings,
        now_utc=now_utc,
    )

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="该邮箱已注册，请直接登录。"
        ) from exc

    set_refresh_cookie(response, raw_refresh, max_age_seconds=max_age, settings=settings)
    access_token, expires_in = create_access_token(new_user.id, new_user.email, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=_to_auth_me(new_user, new_profile, settings),
    )


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthTokenResponse:
    cleaned_email = req.email.strip().lower()
    canonical_email = normalize_email(cleaned_email)
    user = (
        await db.execute(
            select(User).where(
                or_(
                    User.email == cleaned_email,
                    User.canonical_email == canonical_email,
                )
            )
        )
    ).scalar_one_or_none()

    if user is None and cleaned_email == DEMO_EMAIL:
        user, _ = await ensure_demo_account(db)

    if user is None or not await asyncio.to_thread(
        verify_password, req.password, user.password_hash
    ):
        raise HTTPException(status_code=401, detail="邮箱或密码不正确，请重试。")

    sync_user_admin_role(user, settings)
    profile = await _find_or_create_profile(db, user)
    raw_refresh, max_age = issue_refresh_token_record(
        db,
        user_id=user.id,
        remember_me=req.remember_me,
        device_info=extract_device_info(request),
        settings=settings,
    )
    await db.commit()

    set_refresh_cookie(response, raw_refresh, max_age_seconds=max_age, settings=settings)
    access_token, expires_in = create_access_token(user.id, user.email, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=_to_auth_me(user, profile, settings),
    )


@router.post("/login-code", response_model=AuthTokenResponse)
async def login_with_code(
    req: LoginCodeRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthTokenResponse:
    cleaned_email = req.email.strip().lower()
    if not EMAIL_FORMAT_RE.match(cleaned_email):
        raise HTTPException(status_code=422, detail="请输入有效的邮箱地址。")
    canonical_email = normalize_email(cleaned_email)

    user = (
        await db.execute(
            select(User).where(
                or_(
                    User.email == cleaned_email,
                    User.canonical_email == canonical_email,
                )
            )
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="未找到该邮箱对应的账号，请先注册。")

    await verify_email_code(
        db,
        canonical_email=canonical_email,
        purpose="login",
        raw_code=req.code,
        settings=settings,
    )
    user.email_verified = True
    sync_user_admin_role(user, settings)
    profile = await _find_or_create_profile(db, user)
    raw_refresh, max_age = issue_refresh_token_record(
        db,
        user_id=user.id,
        remember_me=req.remember_me,
        device_info=extract_device_info(request),
        settings=settings,
    )
    await db.commit()

    set_refresh_cookie(response, raw_refresh, max_age_seconds=max_age, settings=settings)
    access_token, expires_in = create_access_token(user.id, user.email, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=_to_auth_me(user, profile, settings),
    )


@router.post("/reset-password", response_model=MessageResponse)
async def reset_password(
    req: ResetPasswordRequest,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    cleaned_email = req.email.strip().lower()
    if not EMAIL_FORMAT_RE.match(cleaned_email):
        raise HTTPException(status_code=422, detail="请输入有效的邮箱地址。")
    canonical_email = normalize_email(cleaned_email)
    now_utc = datetime.now(timezone.utc)

    user = (
        await db.execute(
            select(User).where(
                or_(
                    User.email == cleaned_email,
                    User.canonical_email == canonical_email,
                )
            )
        )
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="未找到该邮箱对应的账号。")

    await verify_email_code(
        db,
        canonical_email=canonical_email,
        purpose="reset_password",
        raw_code=req.code,
        settings=settings,
        now_utc=now_utc,
    )
    user.password_hash = await asyncio.to_thread(hash_password, req.new_password)
    user.email_verified = True

    # Revoke ALL active refresh tokens for this user across devices
    await db.execute(
        update(UserRefreshToken)
        .where(
            UserRefreshToken.user_id == user.id,
            UserRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now_utc)
    )
    await db.commit()
    clear_refresh_cookie(response, settings)
    return MessageResponse(message="密码已重置，请使用新密码重新登录。")


@router.post("/refresh", response_model=AuthTokenResponse)
async def refresh_session(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> AuthTokenResponse:
    raw_token = (request.cookies.get(REFRESH_COOKIE_NAME) or "").strip()
    if not raw_token:
        clear_refresh_cookie(response, settings)
        raise HTTPException(status_code=401, detail="登录状态已过期，请重新登录。")

    now_utc = datetime.now(timezone.utc)
    token_hash = hash_refresh_token(raw_token, settings.jwt_secret_key)
    record = (
        await db.execute(
            select(UserRefreshToken).where(UserRefreshToken.token_hash == token_hash)
        )
    ).scalar_one_or_none()
    if record is None or record.revoked_at is not None:
        clear_refresh_cookie(response, settings)
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录。")

    expires = ensure_utc(record.expires_at)
    if expires is None or expires <= now_utc:
        clear_refresh_cookie(response, settings)
        raise HTTPException(status_code=401, detail="登录状态已过期，请重新登录。")

    # Atomic single-use rotation: revoke old token before issuing replacement
    rev_res = await db.execute(
        update(UserRefreshToken)
        .where(
            UserRefreshToken.id == record.id,
            UserRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now_utc)
    )
    if (rev_res.rowcount or 0) == 0:
        await db.rollback()
        clear_refresh_cookie(response, settings)
        raise HTTPException(status_code=401, detail="登录状态已失效，请重新登录。")

    user = await db.get(User, record.user_id)
    if user is None:
        await db.rollback()
        clear_refresh_cookie(response, settings)
        raise HTTPException(status_code=401, detail="账号不存在或已注销，请重新登录。")

    created = ensure_utc(record.created_at) or now_utc
    remember_me = (expires - created) > timedelta(days=2)

    sync_user_admin_role(user, settings)
    profile = await _find_or_create_profile(db, user)
    new_raw_refresh, max_age = issue_refresh_token_record(
        db,
        user_id=user.id,
        remember_me=remember_me,
        device_info=extract_device_info(request),
        settings=settings,
        now_utc=now_utc,
    )
    await db.commit()

    set_refresh_cookie(
        response, new_raw_refresh, max_age_seconds=max_age, settings=settings
    )
    access_token, expires_in = create_access_token(user.id, user.email, settings)
    return AuthTokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=_to_auth_me(user, profile, settings),
    )


@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> MessageResponse:
    raw_token = (request.cookies.get(REFRESH_COOKIE_NAME) or "").strip()
    if raw_token:
        now_utc = datetime.now(timezone.utc)
        token_hash = hash_refresh_token(raw_token, settings.jwt_secret_key)
        await db.execute(
            update(UserRefreshToken)
            .where(
                UserRefreshToken.token_hash == token_hash,
                UserRefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now_utc)
        )
        await db.commit()
    clear_refresh_cookie(response, settings)
    return MessageResponse(message="已安全退出登录。")


@router.get("/me", response_model=AuthMeResponse)
async def get_me(
    auth_pair: tuple[User, UserProfile] = Depends(get_current_user_strict),
    settings: Settings = Depends(get_settings),
) -> AuthMeResponse:
    user, profile = auth_pair
    return _to_auth_me(user, profile, settings)
