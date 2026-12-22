"""Injectable real SMTP email delivery service for Chinese verification code emails."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

from fastapi import Depends

from backend.app.core.config import Settings, get_settings

logger = logging.getLogger("jobpilot.email")

_PURPOSE_LABELS: dict[str, str] = {
    "register": "注册账号",
    "login": "验证码登录",
    "reset_password": "重置密码",
}


class EmailDeliveryError(RuntimeError):
    """Raised when SMTP is unconfigured or fails to deliver a verification email."""


class EmailSender:
    """Abstract interface for outbound verification code delivery."""

    async def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        expires_minutes: int = 5,
    ) -> None:
        raise NotImplementedError


class SmtpEmailSender(EmailSender):
    """Production SMTP sender using stdlib `smtplib` inside a worker thread."""

    def __init__(self, settings: Settings) -> None:
        self._host = (settings.smtp_host or "").strip()
        self._port = int(settings.smtp_port or 465)
        self._user = (settings.smtp_user or "").strip()
        self._password = settings.smtp_password or ""
        self._from = (
            settings.smtp_from or (f"职镜 RoleLens <{self._user}>" if self._user else "")
        ).strip()
        self._use_ssl = bool(settings.smtp_use_ssl)
        self._timeout = float(settings.smtp_timeout_seconds or 15.0)

    def _is_configured(self) -> bool:
        return bool(self._host and self._user and self._password)

    def _build_message(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        expires_minutes: int,
    ) -> EmailMessage:
        purpose_label = _PURPOSE_LABELS.get(purpose, "身份验证")
        msg = EmailMessage()
        msg["Subject"] = f"【职镜 RoleLens】您的{purpose_label}验证码"
        msg["From"] = self._from
        msg["To"] = to_email
        plain_body = (
            f"您好！\n\n"
            f"您正在进行 职镜 RoleLens 平台的【{purpose_label}】操作。\n"
            f"您的 6 位数字验证码为：{code}\n\n"
            f"验证码 {expires_minutes} 分钟内有效，且仅可使用一次。请勿将验证码泄露给他人。\n"
            f"如非本人操作，请忽略此邮件。\n\n"
            f"—— 职镜 RoleLens 团队"
        )
        msg.set_content(plain_body, charset="utf-8")
        return msg

    def _send_sync(self, msg: EmailMessage) -> None:
        if self._use_ssl:
            with smtplib.SMTP_SSL(
                self._host, self._port, timeout=self._timeout
            ) as smtp:
                smtp.login(self._user, self._password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(
                self._host, self._port, timeout=self._timeout
            ) as smtp:
                smtp.ehlo()
                smtp.starttls()
                smtp.ehlo()
                smtp.login(self._user, self._password)
                smtp.send_message(msg)

    async def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        expires_minutes: int = 5,
    ) -> None:
        if not self._is_configured():
            logger.warning(
                "SMTP unconfigured; cannot send verification email (purpose=%s).",
                purpose,
            )
            raise EmailDeliveryError("邮件服务尚未配置，请联系管理员完成发信配置。")

        msg = self._build_message(
            to_email=to_email,
            code=code,
            purpose=purpose,
            expires_minutes=expires_minutes,
        )
        try:
            await asyncio.to_thread(self._send_sync, msg)
        except Exception as exc:
            # Never log SMTP password or plaintext verification code.
            logger.error(
                "SMTP delivery failed: host=%s port=%s ssl=%s purpose=%s error_type=%s",
                self._host,
                self._port,
                self._use_ssl,
                purpose,
                type(exc).__name__,
            )
            raise EmailDeliveryError("验证码邮件发送失败，请稍后重试。") from exc


def get_email_sender(settings: Settings = Depends(get_settings)) -> EmailSender:
    """FastAPI dependency returning the configured SMTP email sender."""
    return SmtpEmailSender(settings)
