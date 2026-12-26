"""Письма: Resend, Brevo или любой SMTP — что задано в окружении."""

from __future__ import annotations

import html
import logging
from email.message import EmailMessage
from email.utils import parseaddr
from urllib.parse import unquote, urlsplit

import aiosmtplib
import httpx

from .config import Settings

log = logging.getLogger(__name__)


class MailError(Exception):
    pass


def layout(title: str, lines: list[str], button: tuple[str, str] | None = None, footer: str = "") -> tuple[str, str]:
    """(текст, HTML). Строки экранируются: в них бывают тексты задач."""
    text = "\n".join([title, "", *lines])
    body = "".join(f'<p style="margin:0 0 8px">{html.escape(x)}</p>' for x in lines)
    if button:
        label, url = button
        text += f"\n\n{label}: {url}"
        body += (
            f'<p style="margin:20px 0"><a href="{html.escape(url)}" style="background:#2f5d50;color:#fff;'
            f'text-decoration:none;padding:12px 20px;border-radius:12px;font-weight:600">{html.escape(label)}</a></p>'
        )
    if footer:
        text += f"\n\n{footer}"
        linked = html.escape(footer)
        for word in footer.split():
            if word.startswith("http"):
                linked = linked.replace(html.escape(word), f'<a href="{html.escape(word)}">{html.escape(word)}</a>')
        body += f'<p style="color:#6f6a63;font-size:13px;margin:16px 0 0">{linked}</p>'
    page = (
        '<div style="background:#f4f1ec;padding:24px;font-family:system-ui,sans-serif;color:#1e2126;font-size:16px">'
        '<div style="max-width:480px;margin:0 auto;background:#fff;border-radius:16px;padding:24px">'
        f'<h1 style="font-size:20px;margin:0 0 14px">{html.escape(title)}</h1>{body}</div></div>'
    )
    return text, page


async def send(s: Settings, to: str, subject: str, content: tuple[str, str], unsubscribe: str = "") -> None:
    text, page = content
    headers = {"List-Unsubscribe": f"<{unsubscribe}>"} if unsubscribe else {}
    name, address = parseaddr(s.mail_from)
    try:
        if s.resend_key:
            await _post(
                "https://api.resend.com/emails",
                {"Authorization": f"Bearer {s.resend_key}"},
                {"from": s.mail_from, "to": [to], "subject": subject, "text": text, "html": page,
                 "headers": headers},
            )
        elif s.brevo_key:
            message = {
                "sender": {"email": address, "name": name or "Мои задачи"}, "to": [{"email": to}],
                "subject": subject, "textContent": text, "htmlContent": page,
            }
            if headers:
                message["headers"] = headers
            await _post("https://api.brevo.com/v3/smtp/email", {"api-key": s.brevo_key}, message)
        else:
            await _smtp(s, to, subject, text, page, headers)
    except (httpx.HTTPError, aiosmtplib.SMTPException, OSError, ValueError) as e:
        # Без текста исключения: в нём бывают адрес получателя и строка подключения.
        log.error("Письмо не ушло: %s", type(e).__name__)
        raise MailError from e


async def _post(url: str, headers: dict, body: dict) -> None:
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(url, headers=headers, json=body)
    if r.status_code >= 300:
        log.error("Почтовый сервис ответил %s", r.status_code)
        raise MailError


async def _smtp(s: Settings, to: str, subject: str, text: str, page: str, headers: dict) -> None:
    u = urlsplit(s.smtp_url)
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = s.mail_from, to, subject
    for key, value in headers.items():
        message[key] = value
    message.set_content(text)
    message.add_alternative(page, subtype="html")
    tls = u.scheme == "smtps"
    await aiosmtplib.send(
        message, hostname=u.hostname, port=u.port or (465 if tls else 587), use_tls=tls,
        username=unquote(u.username) if u.username else None,
        password=unquote(u.password) if u.password else None, timeout=20,
    )
