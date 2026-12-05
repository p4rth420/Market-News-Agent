"""Phase 7 delivery: Telegram bot and/or SMTP email. Each is skipped when unconfigured."""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

import requests

from . import config

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 4000  # API limit is 4096 characters per message


def _split(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split on blank lines so no message cuts an idea (or an HTML tag) in half."""
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        candidate = f"{cur}\n\n{block}" if cur else block
        if len(candidate) <= limit:
            cur = candidate
            continue
        if cur:
            chunks.append(cur)
        cur = block[:limit]
    if cur:
        chunks.append(cur)
    return chunks


def telegram_configured() -> bool:
    return bool(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)


def email_configured() -> bool:
    return bool(config.SMTP_HOST and config.EMAIL_TO)


def send_telegram(text_html: str) -> int:
    url = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage"
    sent = 0
    for chunk in _split(text_html):
        resp = requests.post(url, timeout=30, json={
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        })
        if not resp.ok:
            raise RuntimeError(f"Telegram error {resp.status_code}: {resp.text[:200]}")
        sent += 1
    return sent


def send_email(subject: str, html_body: str, text_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.EMAIL_FROM
    msg["To"] = config.EMAIL_TO
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as smtp:
        smtp.starttls()
        if config.SMTP_USER:
            smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
        smtp.send_message(msg)


def deliver(subject: str, html_body: str, text_body: str, telegram_html: str) -> list[str]:
    """Send through every configured channel. Returns human-readable results."""
    results = []
    if telegram_configured():
        try:
            results.append(f"Telegram: sent {send_telegram(telegram_html)} message(s)")
        except Exception as exc:
            results.append(f"Telegram: FAILED ({exc})")
    if email_configured() and config.SMTP_USER and not config.SMTP_PASSWORD:
        results.append("Email: skipped (SMTP_PASSWORD is empty in .env)")
    elif email_configured():
        try:
            send_email(subject, html_body, text_body)
            results.append(f"Email: sent to {config.EMAIL_TO}")
        except Exception as exc:
            results.append(f"Email: FAILED ({exc})")
    if not results:
        results.append("No delivery channel configured (set TELEGRAM_* or SMTP_* in .env); report saved to disk only")
    return results
