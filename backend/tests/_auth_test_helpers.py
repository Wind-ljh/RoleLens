"""Shared offline test helpers for SMTP verification code mocking (Phase 5J)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.services.email_service import EmailDeliveryError, EmailSender


class FakeEmailSender(EmailSender):
    """In-memory mock capturing outbound verification codes without touching SMTP."""

    def __init__(self) -> None:
        self.sent: list[dict[str, str]] = []
        self.fail_next_error: str | None = None

    async def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        expires_minutes: int = 5,
    ) -> None:
        if self.fail_next_error is not None:
            msg = self.fail_next_error
            self.fail_next_error = None
            raise EmailDeliveryError(msg)
        self.sent.append(
            {
                "to_email": to_email,
                "code": code,
                "purpose": purpose,
                "expires_minutes": str(expires_minutes),
            }
        )

    def last_code(self, to_email: str | None = None) -> str:
        for entry in reversed(self.sent):
            if to_email is None or entry["to_email"].lower() == to_email.lower():
                return entry["code"]
        raise AssertionError(f"No verification code captured for {to_email!r}")


def request_and_get_code(
    client: TestClient,
    sender: FakeEmailSender,
    email: str,
    purpose: str = "register",
    *,
    headers: dict[str, str] | None = None,
) -> str:
    resp = client.post(
        "/api/auth/send-code",
        json={"email": email, "purpose": purpose},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return sender.last_code(email)


def register_verified_user(
    client: TestClient,
    sender: FakeEmailSender,
    email: str,
    password: str = "Password123!",
    *,
    nickname: str | None = None,
    remember_me: bool = True,
    headers: dict[str, str] | None = None,
) -> Any:
    code = request_and_get_code(client, sender, email, "register", headers=headers)
    payload: dict[str, Any] = {
        "email": email,
        "password": password,
        "code": code,
        "remember_me": remember_me,
    }
    if nickname is not None:
        payload["nickname"] = nickname
    return client.post("/api/auth/register", json=payload, headers=headers)
