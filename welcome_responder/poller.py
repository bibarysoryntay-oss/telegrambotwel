"""Опрос Instagram API вместо вебхуков: новые комментарии и сообщения в директе.

Бот сам раз в POLL_INTERVAL секунд спрашивает Instagram, что нового, поэтому ему не нужны
ни домен, ни открытые порты. Отвечать на то, что было до первого запуска, бот не будет.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import DB, iso, now
from .webhook import Comment, DirectMessage

log = logging.getLogger(__name__)

MAX_AGE = timedelta(hours=24)  # старше — не отвечаем (в директ Instagram и не даст: окно 24 часа)


def parse_ts(value: str) -> datetime:
    """Время Instagram: 2026-12-13T10:00:00+0000."""
    v = (value or "").replace("Z", "+00:00")
    if len(v) > 5 and v[-5] in "+-" and v[-3] != ":":
        v = v[:-2] + ":" + v[-2:]
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class InstagramPoller:
    def __init__(self, ig, db: DB, responder, ig_user_id: str, interval: float, notify, heartbeat: Path | None = None):
        self.ig = ig
        self.db = db
        self.responder = responder
        self.me = ig_user_id
        self.interval = interval
        self.notify = notify
        self.heartbeat = heartbeat
        self._errors = 0
        self._last_alert: float | None = None

    def since(self) -> datetime:
        """С какого момента отвечаем: время первого запуска бота (хранится в базе)."""
        v = self.db.get_value("poll_since")
        if not v:
            v = iso(now())
            self.db.set_value("poll_since", v)
        return max(datetime.fromisoformat(v), now() - MAX_AGE)

    # ------------------------------------------------------------------ комментарии
    async def poll_comments(self, since: datetime) -> list[Comment]:
        events: list[Comment] = []
        for media in await self.ig.recent_media(self.me):
            mid, count = media.get("id", ""), str(media.get("comments_count", ""))
            key = f"cc:{mid}"
            if self.db.get_value(key) == count:
                continue  # новых комментариев под этим постом нет
            for c in await self.ig.media_comments(mid):
                frm = c.get("from") or {}
                uid = frm.get("id", "")
                if uid and uid == self.me:
                    continue
                if parse_ts(c.get("timestamp", "")) <= since or self.db.is_seen(f"comment:{c.get('id')}"):
                    continue
                events.append(Comment(
                    comment_id=c.get("id", ""), user_id=uid,
                    username=frm.get("username") or c.get("username", ""),
                    text=(c.get("text") or "").strip(), media_id=mid,
                ))
            self.db.set_value(key, count)
        events.sort(key=lambda e: e.comment_id)
        return events

    # ------------------------------------------------------------------ директ
    async def poll_messages(self, since: datetime) -> list[DirectMessage]:
        events: list[tuple[datetime, DirectMessage]] = []
        for conv in await self.ig.conversations():
            cid, updated = conv.get("id", ""), conv.get("updated_time", "")
            key = f"conv:{cid}"
            if parse_ts(updated) <= since:
                continue
            # Время обновления — с точностью до секунды: недавние переписки перепроверяем всегда,
            # чтобы не пропустить сообщение, пришедшее в ту же секунду, что и прошлая проверка.
            if self.db.get_value(key) == updated and parse_ts(updated) < now() - timedelta(minutes=2):
                continue
            for m in await self.ig.conversation_messages(cid):
                ts = parse_ts(m.get("created_time", ""))
                mid = m.get("id", "")
                if ts <= since or not mid:
                    continue
                frm = m.get("from") or {}
                to = ((m.get("to") or {}).get("data") or [{}])[0]
                ours = frm.get("id") == self.me
                client = to if ours else frm
                if client.get("username"):
                    self.db.set_username(client.get("id", ""), client["username"])
                if not ours and self.db.is_seen(f"in:{mid}"):
                    continue
                if ours and (self.db.is_seen(f"out:{mid}") or self.db.is_seen(f"echo:{mid}")):
                    continue
                events.append((ts, DirectMessage(
                    mid=mid, user_id=client.get("id", ""), text=(m.get("message") or "").strip(),
                    has_attachment=bool(m.get("attachments")), is_echo=ours,
                )))
            self.db.set_value(key, updated)
        events.sort(key=lambda x: x[0])
        return [e for _, e in events]

    # ------------------------------------------------------------------ цикл
    async def poll_once(self) -> int:
        since = self.since()
        events: list = await self.poll_comments(since)
        events += await self.poll_messages(since)
        if events:
            await self.responder.handle(events)
        if self.heartbeat:
            self.heartbeat.write_text(iso(now()))
        return len(events)

    async def run(self) -> None:
        log.info("Опрос Instagram каждые %s с", self.interval)
        while True:
            delay = self.interval
            try:
                n = await self.poll_once()
                if n:
                    log.info("Instagram: новых событий %s", n)
                if self._errors:
                    log.info("Instagram снова отвечает")
                self._errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._errors += 1
                msg = str(e)
                log.warning("Опрос Instagram не удался (%s подряд): %s", self._errors, msg)
                if "limit" in msg.lower() or "(#4)" in msg or "(#17)" in msg or "(#613)" in msg:
                    delay = 300  # упёрлись в лимит запросов — подождать
                else:
                    delay = min(self.interval * 2 ** min(self._errors, 4), 300)
                # Сообщить менеджерам, если не работает дольше ~5 минут (не чаще раза в час)
                if self._errors >= 5 and (self._last_alert is None or time.monotonic() - self._last_alert > 3600):
                    self._last_alert = time.monotonic()
                    await self.notify("⚠️ Бот не может получить данные из Instagram: "
                                      f"{msg[:300]}\nЧаще всего это истёкший токен IG_PAGE_ACCESS_TOKEN.", [])
            await asyncio.sleep(delay)
