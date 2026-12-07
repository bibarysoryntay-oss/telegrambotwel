"""Разбор вебхуков Instagram (Meta): проверка подписи, сообщения в директ и комментарии."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass


@dataclass
class DirectMessage:
    mid: str
    user_id: str          # IGSID клиента (у исходящих эхо — получатель)
    text: str
    has_attachment: bool = False
    is_echo: bool = False  # сообщение отправлено с нашего аккаунта (ботом или человеком)


@dataclass
class Comment:
    comment_id: str
    user_id: str
    username: str
    text: str
    media_id: str = ""
    parent_id: str = ""


def verify_signature(app_secret: str, body: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256: sha256=<hmac(app_secret, body)>."""
    if not app_secret:
        return True  # проверка отключена (только для локальной отладки)
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


def parse_events(payload: dict, own_ig_id: str = "") -> list[DirectMessage | Comment]:
    events: list[DirectMessage | Comment] = []
    if payload.get("object") not in ("instagram", "page"):
        return events
    for entry in payload.get("entry", []) or []:
        for m in entry.get("messaging", []) or []:
            msg = m.get("message")
            if not msg or msg.get("is_deleted") or msg.get("is_unsupported"):
                continue  # реакции, прочтения, удаления и т.п.
            is_echo = bool(msg.get("is_echo"))
            sender = (m.get("sender") or {}).get("id", "")
            recipient = (m.get("recipient") or {}).get("id", "")
            user_id = recipient if is_echo else sender
            if not is_echo and own_ig_id and sender == own_ig_id:
                continue
            events.append(DirectMessage(
                mid=msg.get("mid", ""),
                user_id=user_id,
                text=(msg.get("text") or "").strip(),
                has_attachment=bool(msg.get("attachments")),
                is_echo=is_echo,
            ))
        for ch in entry.get("changes", []) or []:
            if ch.get("field") != "comments":
                continue
            v = ch.get("value") or {}
            frm = v.get("from") or {}
            if own_ig_id and frm.get("id") == own_ig_id:
                continue  # наш собственный ответ
            events.append(Comment(
                comment_id=v.get("id", ""),
                user_id=frm.get("id", ""),
                username=frm.get("username", ""),
                text=(v.get("text") or "").strip(),
                media_id=(v.get("media") or {}).get("id", ""),
                parent_id=v.get("parent_id", "") or "",
            ))
    return events
