"""Отправка ответов через Instagram API (вход через Facebook, токен страницы)."""

from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger(__name__)

DM_LIMIT = 1000  # максимум символов в одном сообщении директа


class InstagramError(RuntimeError):
    pass


def split_dm(text: str, limit: int = DM_LIMIT) -> list[str]:
    text = text.strip()
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        parts.append(text)
    return parts


class InstagramClient:
    def __init__(self, page_id: str, page_token: str, api_version: str = "v24.0"):
        self.page_id = page_id or "me"
        self.token = page_token
        self.base = f"https://graph.facebook.com/{api_version}"
        self._session: aiohttp.ClientSession | None = None

    async def _req(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None) -> dict:
        if not self.token:
            raise InstagramError("Не задан IG_PAGE_ACCESS_TOKEN.")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        params = {**(params or {}), "access_token": self.token}
        async with self._session.request(method, f"{self.base}/{path}", params=params, json=json) as resp:
            data = await resp.json(content_type=None) if resp.content_length != 0 else {}
            if resp.status != 200 or (isinstance(data, dict) and "error" in data):
                err = (data or {}).get("error", {}) if isinstance(data, dict) else {}
                raise InstagramError(f"HTTP {resp.status}: {err.get('message') or data}")
            return data or {}

    async def send_dm(self, user_id: str, text: str) -> list[str]:
        """Сообщение в директ. Возвращает id отправленных сообщений."""
        mids = []
        for part in split_dm(text):
            data = await self._req("POST", f"{self.page_id}/messages",
                                   json={"recipient": {"id": user_id}, "message": {"text": part}})
            mids.append(data.get("message_id", ""))
        return mids

    async def private_reply(self, comment_id: str, text: str) -> list[str]:
        """Приватный ответ на комментарий: приходит автору в директ (один раз на комментарий)."""
        data = await self._req("POST", f"{self.page_id}/messages",
                               json={"recipient": {"comment_id": comment_id}, "message": {"text": split_dm(text)[0]}})
        return [data.get("message_id", "")]

    async def reply_comment(self, comment_id: str, text: str) -> str:
        data = await self._req("POST", f"{comment_id}/replies", params={"message": text[:2200]})
        return data.get("id", "")

    # --- чтение (опрос вместо вебхуков) ---
    async def recent_media(self, ig_user_id: str, limit: int = 10) -> list[dict]:
        data = await self._req("GET", f"{ig_user_id}/media",
                               params={"fields": "id,comments_count,timestamp", "limit": str(limit)})
        return data.get("data", [])

    async def media_comments(self, media_id: str, limit: int = 50) -> list[dict]:
        data = await self._req("GET", f"{media_id}/comments",
                               params={"fields": "id,text,timestamp,username,from", "limit": str(limit)})
        return data.get("data", [])

    async def conversations(self, limit: int = 20) -> list[dict]:
        data = await self._req("GET", f"{self.page_id}/conversations",
                               params={"platform": "instagram", "fields": "id,updated_time", "limit": str(limit)})
        return data.get("data", [])

    async def conversation_messages(self, conversation_id: str, limit: int = 10) -> list[dict]:
        data = await self._req("GET", conversation_id,
                               params={"fields": f"messages.limit({limit}){{id,created_time,from,to,message,attachments}}"})
        return (data.get("messages") or {}).get("data", [])

    async def username(self, user_id: str) -> str:
        try:
            data = await self._req("GET", user_id, params={"fields": "username"})
            return data.get("username", "")
        except Exception as e:  # не критично
            log.info("username lookup failed for %s: %s", user_id, e)
            return ""

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
