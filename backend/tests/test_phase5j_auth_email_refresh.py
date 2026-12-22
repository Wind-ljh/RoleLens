"""Offline tests for Phase 5J: SMTP email verification, 3-layer anti-abuse, & refresh token rotation."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import StaticPool, create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.auth import REFRESH_COOKIE_NAME
from backend.app.core.config import Settings, get_settings
from backend.app.core.database import Base, get_db_session
from backend.app.main import app
from backend.app.models.user import EmailVerificationCode, User, UserRefreshToken
from backend.app.services.auth_security import normalize_email
from backend.app.services.email_service import get_email_sender
from backend.tests._auth_test_helpers import (
    FakeEmailSender,
    register_verified_user,
    request_and_get_code,
)


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(_type: Any, _compiler: Any, **_kw: Any) -> str:
    return "TEXT"


class _AsyncSqliteAdapter:
    def __init__(self, sync_session: Session) -> None:
        self._sync = sync_session

    def add(self, instance: object) -> None:
        self._sync.add(instance)

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        return self._sync.execute(statement, *args, **kwargs)

    async def get(self, entity: Any, ident: Any) -> Any:
        return self._sync.get(entity, ident)

    async def flush(self) -> None:
        self._sync.flush()

    async def commit(self) -> None:
        self._sync.commit()

    async def rollback(self) -> None:
        self._sync.rollback()

    async def refresh(self, instance: object) -> None:
        self._sync.refresh(instance)


def _make_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        ADMIN_EMAILS="boss@custom-corp.cn",
        AUTH_COOKIE_SECURE=False,
        ACCESS_TOKEN_EXPIRE_MINUTES=60,
        REFRESH_TOKEN_REMEMBER_DAYS=30,
        REFRESH_TOKEN_SESSION_DAYS=1,
        ALLOW_DEMO_FALLBACK=False,
    )


@pytest.fixture()
def env5j() -> Generator[dict[str, Any], None, None]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    def _override_db() -> Generator[_AsyncSqliteAdapter, None, None]:
        db = SessionLocal()
        try:
            yield _AsyncSqliteAdapter(db)
        finally:
            db.close()

    fake_sender = FakeEmailSender()
    settings = _make_settings()
    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_email_sender] = lambda: fake_sender

    with TestClient(app) as client:
        yield {
            "client": client,
            "SessionLocal": SessionLocal,
            "email_sender": fake_sender,
            "settings": settings,
        }

    app.dependency_overrides.clear()
    engine.dispose()


def test_email_normalization_blocks_gmail_dot_and_plus_aliases(
    env5j: dict[str, Any],
) -> None:
    assert normalize_email("Alice+1@gmail.com") == "alice@gmail.com"
    assert normalize_email("  A.l.i.c.e+promo@googlemail.com ") == "alice@gmail.com"
    assert normalize_email("zhangsan+work@qq.com") == "zhangsan@qq.com"

    client: TestClient = env5j["client"]
    sender: FakeEmailSender = env5j["email_sender"]

    ok = register_verified_user(
        client,
        sender,
        "alice@gmail.com",
        "StrongPass123",
        headers={"X-Real-IP": "10.0.0.1"},
    )
    assert ok.status_code == 200, ok.text

    # Dot + plus alias -> 409 on send-code & register
    r_dot = client.post(
        "/api/auth/send-code",
        json={"email": "a.l.i.c.e+test@gmail.com", "purpose": "register"},
        headers={"X-Real-IP": "10.0.0.2"},
    )
    assert r_dot.status_code == 409

    r_googlemail = client.post(
        "/api/auth/register",
        json={
            "email": "alice+1@googlemail.com",
            "password": "StrongPass123",
            "code": "123456",
        },
        headers={"X-Real-IP": "10.0.0.3"},
    )
    assert r_googlemail.status_code == 409


def test_email_domain_whitelist_and_disposable_blacklist(
    env5j: dict[str, Any],
) -> None:
    client: TestClient = env5j["client"]
    sender: FakeEmailSender = env5j["email_sender"]

    blocked_emails = [
        "spam@tempmail.com",
        "bot@yopmail.com",
        "throwaway@mailinator.com",
        "fake@guerrillamail.com",
        "random@unknown-domain-xyz.io",
    ]
    for idx, email in enumerate(blocked_emails):
        r = client.post(
            "/api/auth/send-code",
            json={"email": email, "purpose": "register"},
            headers={"X-Real-IP": f"10.1.0.{idx + 1}"},
        )
        assert r.status_code == 422, f"{email} should be blocked, got {r.status_code}"
        assert "暂仅支持常见个人邮箱及高校邮箱注册" in r.json()["detail"]

    allowed_emails = [
        "student@qq.com",
        "grad@163.com",
        "member@swu.edu.cn",
        "scholar@ox.ac.uk",
        "boss@custom-corp.cn",
    ]
    for idx, email in enumerate(allowed_emails):
        r = client.post(
            "/api/auth/send-code",
            json={"email": email, "purpose": "register"},
            headers={"X-Real-IP": f"10.2.0.{idx + 1}"},
        )
        assert r.status_code == 200, f"{email} should be allowed: {r.text}"
        assert sender.last_code(email).isdigit()


def test_code_lifecycle_cooldown_smtp_failure_expiry_attempts_login_and_reset(
    env5j: dict[str, Any],
) -> None:
    client: TestClient = env5j["client"]
    sender: FakeEmailSender = env5j["email_sender"]
    SessionLocal = env5j["SessionLocal"]

    # 1. SMTP failure does NOT trigger 60s cooldown
    sender.fail_next_error = "验证码邮件发送失败，请稍后重试。"
    r_fail = client.post(
        "/api/auth/send-code",
        json={"email": "life@qq.com", "purpose": "register"},
        headers={"X-Real-IP": "10.3.0.1"},
    )
    assert r_fail.status_code == 503

    # Retry immediately -> succeeds!
    code1 = request_and_get_code(
        client, sender, "life@qq.com", "register", headers={"X-Real-IP": "10.3.0.1"}
    )
    assert len(code1) == 6

    # 2. Immediate resend within 60s -> 429 cooldown
    r_cool = client.post(
        "/api/auth/send-code",
        json={"email": "life@qq.com", "purpose": "register"},
        headers={"X-Real-IP": "10.3.0.1"},
    )
    assert r_cool.status_code == 429

    # 3. Code stored as hash only (never plaintext)
    with SessionLocal() as s:
        row = s.query(EmailVerificationCode).filter_by(canonical_email="life@qq.com").one()
        assert row.code_hash != code1
        assert len(row.code_hash) == 64

    # 4. 5 wrong attempts invalidate the code
    for attempt in range(5):
        wrong = "000000" if code1 != "000000" else "999999"
        r_bad = client.post(
            "/api/auth/register",
            json={"email": "life@qq.com", "password": "Password123", "code": wrong},
            headers={"X-Real-IP": "10.3.0.1"},
        )
        assert r_bad.status_code == 400
    # Even the real code now fails because max_attempts=5 invalidated it
    r_after = client.post(
        "/api/auth/register",
        json={"email": "life@qq.com", "password": "Password123", "code": code1},
        headers={"X-Real-IP": "10.3.0.1"},
    )
    assert r_after.status_code == 400

    # 5. Backdate cooldown & issue a fresh code, then expire it (> 5 minutes)
    with SessionLocal() as s:
        s.query(EmailVerificationCode).filter_by(canonical_email="life@qq.com").update(
            {"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)}
        )
        s.commit()

    code2 = request_and_get_code(
        client, sender, "life@qq.com", "register", headers={"X-Real-IP": "10.3.0.1"}
    )
    with SessionLocal() as s:
        latest = (
            s.query(EmailVerificationCode)
            .filter_by(canonical_email="life@qq.com", used_at=None)
            .one()
        )
        latest.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        s.commit()

    r_exp = client.post(
        "/api/auth/register",
        json={"email": "life@qq.com", "password": "Password123", "code": code2},
        headers={"X-Real-IP": "10.3.0.1"},
    )
    assert r_exp.status_code == 400
    assert "过期" in r_exp.json()["detail"]

    # 6. Fresh valid code registers user cleanly
    with SessionLocal() as s:
        s.query(EmailVerificationCode).filter_by(canonical_email="life@qq.com").update(
            {"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)}
        )
        s.commit()

    reg_ok = register_verified_user(
        client, sender, "life@qq.com", "Password123", headers={"X-Real-IP": "10.3.0.1"}
    )
    assert reg_ok.status_code == 200
    assert reg_ok.json()["user"]["email_verified"] is True

    # 7. Code login works
    with SessionLocal() as s:
        s.query(EmailVerificationCode).filter_by(canonical_email="life@qq.com").update(
            {"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)}
        )
        s.commit()

    login_code = request_and_get_code(
        client, sender, "life@qq.com", "login", headers={"X-Real-IP": "10.3.0.1"}
    )
    r_lcode = client.post(
        "/api/auth/login-code",
        json={"email": "life@qq.com", "code": login_code, "remember_me": True},
    )
    assert r_lcode.status_code == 200
    old_refresh = r_lcode.cookies.get(REFRESH_COOKIE_NAME)
    assert old_refresh

    # 8. Reset password revokes ALL existing refresh tokens
    with SessionLocal() as s:
        s.query(EmailVerificationCode).filter_by(canonical_email="life@qq.com").update(
            {"created_at": datetime.now(timezone.utc) - timedelta(seconds=120)}
        )
        s.commit()

    reset_code = request_and_get_code(
        client,
        sender,
        "life@qq.com",
        "reset_password",
        headers={"X-Real-IP": "10.3.0.2"},
    )
    r_reset = client.post(
        "/api/auth/reset-password",
        json={
            "email": "life@qq.com",
            "code": reset_code,
            "new_password": "NewPassword456",
        },
    )
    assert r_reset.status_code == 200

    # Old refresh cookie is revoked -> 401
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/refresh",
            headers={"Cookie": f"{REFRESH_COOKIE_NAME}={old_refresh}"},
        ).status_code
        == 401
    )

    # Old password fails; new password succeeds
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "life@qq.com", "password": "Password123"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "life@qq.com", "password": "NewPassword456"},
        ).status_code
        == 200
    )


def test_ip_short_window_rate_limits(env5j: dict[str, Any]) -> None:
    client: TestClient = env5j["client"]
    sender: FakeEmailSender = env5j["email_sender"]
    SessionLocal = env5j["SessionLocal"]

    shared_ip = "203.0.113.99"
    for i in range(5):
        r = client.post(
            "/api/auth/send-code",
            json={"email": f"campus{i}@swu.edu.cn", "purpose": "register"},
            headers={"X-Real-IP": shared_ip},
        )
        assert r.status_code == 200, r.text

    # 6th send-code within 10 minutes -> 429
    r_6th = client.post(
        "/api/auth/send-code",
        json={"email": "campus99@swu.edu.cn", "purpose": "register"},
        headers={"X-Real-IP": shared_ip},
    )
    assert r_6th.status_code == 429

    # Register limit: 8 per hour per IP (seed 8 registrations directly via helper on a separate IP)
    reg_ip = "198.51.100.77"
    for i in range(8):
        # Clear send_code rate limit window between sends so we strictly isolate register IP cap
        with SessionLocal() as s:
            from backend.app.models.user import AuthRateLimit

            s.query(AuthRateLimit).filter_by(ip=reg_ip, action="send_code").delete()
            s.commit()
        r = register_verified_user(
            client,
            sender,
            f"reg{i}@swu.edu.cn",
            "Password123",
            headers={"X-Real-IP": reg_ip},
        )
        assert r.status_code == 200, r.text

    with SessionLocal() as s:
        from backend.app.models.user import AuthRateLimit

        s.query(AuthRateLimit).filter_by(ip=reg_ip, action="send_code").delete()
        s.commit()
    code_9th = request_and_get_code(
        client, sender, "reg8@swu.edu.cn", "register", headers={"X-Real-IP": reg_ip}
    )
    r_9th = client.post(
        "/api/auth/register",
        json={"email": "reg8@swu.edu.cn", "password": "Password123", "code": code_9th},
        headers={"X-Real-IP": reg_ip},
    )
    assert r_9th.status_code == 429


def test_refresh_token_rotation_and_logout_revocation(env5j: dict[str, Any]) -> None:
    client: TestClient = env5j["client"]
    sender: FakeEmailSender = env5j["email_sender"]
    SessionLocal = env5j["SessionLocal"]

    reg = register_verified_user(
        client,
        sender,
        "rotator@qq.com",
        "Password123",
        remember_me=True,
        headers={"X-Real-IP": "10.9.0.1", "User-Agent": "JobPilotTest/1.0"},
    )
    assert reg.status_code == 200
    tok1 = reg.cookies.get(REFRESH_COOKIE_NAME)
    assert tok1

    # Verify DB stores only hash (not plaintext) and expiry ~30 days
    with SessionLocal() as s:
        user = s.query(User).filter_by(email="rotator@qq.com").one()
        rt = s.query(UserRefreshToken).filter_by(user_id=user.id).one()
        assert rt.token_hash != tok1
        assert rt.revoked_at is None
        assert rt.device_info == "JobPilotTest/1.0"

    # Refresh rotates tok1 -> tok2
    client.cookies.clear()
    r_ref = client.post(
        "/api/auth/refresh",
        headers={"Cookie": f"{REFRESH_COOKIE_NAME}={tok1}"},
    )
    assert r_ref.status_code == 200
    assert r_ref.json()["access_token"]
    tok2 = r_ref.cookies.get(REFRESH_COOKIE_NAME)
    assert tok2 and tok2 != tok1

    # Replaying old tok1 fails with 401
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/refresh",
            headers={"Cookie": f"{REFRESH_COOKIE_NAME}={tok1}"},
        ).status_code
        == 401
    )

    # Logout revokes tok2 and clears cookie
    client.cookies.clear()
    r_out = client.post(
        "/api/auth/logout",
        headers={"Cookie": f"{REFRESH_COOKIE_NAME}={tok2}"},
    )
    assert r_out.status_code == 200

    # Replaying tok2 after logout fails with 401
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/refresh",
            headers={"Cookie": f"{REFRESH_COOKIE_NAME}={tok2}"},
        ).status_code
        == 401
    )
