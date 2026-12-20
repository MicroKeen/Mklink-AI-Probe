"""SMTP over implicit TLS for MKLink registration. No console delivery fallback."""

from __future__ import annotations

import os
import re
import smtplib
import ssl
from email.message import EmailMessage

from .store import CODE_TTL, StoreError, normalize_email


def _settings():
    try:
        host = os.environ["MKLINK_RELAY_SMTP_HOST"]
        port = int(os.environ.get("MKLINK_RELAY_SMTP_PORT", "465"))
        sender = normalize_email(os.environ["MKLINK_RELAY_SMTP_FROM"])
        username = os.environ.get("MKLINK_RELAY_SMTP_USER")
        password = os.environ.get("MKLINK_RELAY_SMTP_PASSWORD")
        if not host or not 1 <= port <= 65535 or bool(username) != bool(password):
            raise StoreError("mail_unavailable")
        return host, port, sender, username, password
    except (KeyError, ValueError):
        raise StoreError("mail_unavailable") from None


def mail_enabled() -> bool:
    try:
        _settings()
        return True
    except StoreError:
        return False


def send_code(email: str, code: str) -> None:
    recipient = normalize_email(email)
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code):
        raise StoreError("invalid_code")
    host, port, sender, username, password = _settings()
    try:
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = recipient
        msg["Subject"] = "MKLink 远程协助注册验证码"
        msg.set_content(
            f"你的 MKLink 注册验证码是 {code}，{CODE_TTL // 60} 分钟内有效。\n"
            "请勿把验证码转发给他人。如果没有申请注册，可忽略此邮件。"
        )
        with smtplib.SMTP_SSL(host, port, timeout=10, context=ssl.create_default_context()) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(msg)
    except (KeyError, ValueError, OSError, OverflowError):
        # SMTP responses can include addresses and account configuration.
        raise StoreError("mail_unavailable") from None
