"""Email delivery adapter. `console` (default in development) logs the message instead of sending it, and
keeps the last messages in memory so tests can read reset links. `smtp` sends via the configured server."""

from __future__ import annotations

import logging
import smtplib
from collections import deque
from dataclasses import dataclass
from email.message import EmailMessage

from app.core.config import get_settings

log = logging.getLogger("nodus.email")


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    body: str


outbox: deque[OutgoingEmail] = deque(maxlen=50)


def send_email(to: str, subject: str, body: str) -> str:
    """Returns delivery status: 'simulated' | 'sent' | 'failed'."""
    settings = get_settings()
    message = OutgoingEmail(to=to, subject=subject, body=body)
    if settings.email_provider == "console" or not settings.smtp_host:
        outbox.append(message)
        log.info("email_simulated", extra={"to_domain": to.split("@")[-1], "subject": subject})
        return "simulated"
    try:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = settings.email_from, to, subject
        msg.set_content(body)
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
        return "sent"
    except Exception:  # noqa: BLE001
        log.exception("email_failed")
        return "failed"
