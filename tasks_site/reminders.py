"""Напоминания утром и вечером по часовому поясу каждого человека + копия базы раз в сутки."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from . import mail, push
from . import tasks as T
from .config import Settings
from .db import DB
from .security import digest

log = logging.getLogger(__name__)

# Сервер перезапускался в 09:00 — напомним позже; через три часа уже незачем.
LATE = timedelta(hours=3)


def plural(n: int, one: str, few: str, many: str) -> str:
    tens, last = n % 100, n % 10
    word = many if 10 < tens < 20 else one if last == 1 else few if 1 < last < 5 else many
    return f"{n} {word}"


def morning_text(state: dict[str, Any], today: date) -> tuple[str, list[str]]:
    items = [t for t in T.today_tasks(state, today) if not t.done]
    if not items:
        return "Доброе утро!", ["На сегодня дел пока нет. Запишите, что хотите сделать."]
    moved = sum(t.moved for t in items)
    head = f"На сегодня {plural(len(items), 'дело', 'дела', 'дел')}" + (f", {moved} перенесено" if moved else "")
    rest = len(items) - 3
    return "Доброе утро!", [head, *(f"• {t.text}" for t in items[:3]), *([f"и ещё {rest}"] if rest > 0 else [])]


def evening_text(state: dict[str, Any], today: date) -> tuple[str, list[str]] | None:
    """None — за день не было ни задач, ни привычек."""
    items = T.today_tasks(state, today)
    habits = T.daily_habits(state, today)
    if not items and not habits:
        return None
    parts = []
    if items:
        parts.append(f"сделано {sum(t.done for t in items)} из {len(items)}")
    if habits:
        parts.append(f"привычки {sum(done for _, done in habits)} из {len(habits)}")
    lines = [", ".join(parts).capitalize()]
    left = [t.text for t in items if not t.done]
    if left:
        lines.append("Не успели, перейдёт на завтра:")
        lines += [f"• {x}" for x in left[:3]] + ([f"и ещё {len(left) - 3}"] if len(left) > 3 else [])
    elif items:
        lines.append("Все дела сделаны.")
    return "Итоги дня", lines


def due(now: datetime, at: str) -> bool:
    hours, minutes = map(int, at.split(":"))
    start = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    return start <= now < start + LATE


def unsubscribe_url(s: Settings, user_id: int) -> str:
    return f"{s.app_url}/unsubscribe?u={user_id}&s={digest(s.secret_key, 'unsubscribe', str(user_id))}"


async def tick(s: Settings, db: DB, now: datetime | None = None) -> int:
    """Один проход: кому пора — отправить. Возвращает число отправленных напоминаний."""
    now = now or datetime.now(timezone.utc)
    sent = 0
    people = db.all(
        "SELECT u.id, u.email, u.email_verified, st.timezone, st.morning_time, st.evening_time, st.email_on, "
        "st.push_on AND EXISTS (SELECT 1 FROM push_subscriptions p WHERE p.user_id = u.id) AS push "
        "FROM users u JOIN settings st ON st.user_id = u.id"
    )
    for p in people:
        by_mail = bool(s.mail and p["email_on"] and p["email_verified"])
        if not p["push"] and not by_mail:
            continue
        local = now.astimezone(ZoneInfo(p["timezone"]))
        for kind, at in (("morning", p["morning_time"]), ("evening", p["evening_time"])):
            if not due(local, at):
                continue
            day = local.date()
            # Отметка раньше отправки: сбой посередине — лучше не напомнить, чем дважды.
            if not db.run(
                "INSERT OR IGNORE INTO reminders_sent(user_id, day, kind) VALUES (?,?,?)",
                p["id"], day.isoformat(), kind,
            ):
                continue
            state = db.get_state(p["id"])
            message = (morning_text if kind == "morning" else evening_text)(state, day)
            if message is None:
                continue
            title, lines = message
            if p["push"]:
                await push.notify(s, db, p["id"], title, "\n".join(lines), kind)
            if by_mail:
                url = unsubscribe_url(s, p["id"])
                content = mail.layout(title, lines, ("Открыть «Сегодня»", s.app_url + "/"),
                                      f"Отключить напоминания: {url}")
                try:
                    await mail.send(s, p["email"], f"{title} {lines[0]}", content, url)
                except mail.MailError:
                    pass  # уже в логе
            sent += 1
    return sent


async def loop(s: Settings, db: DB) -> None:
    while True:
        await asyncio.sleep(60 - time.time() % 60)
        try:
            await tick(s, db)
            if await asyncio.to_thread(db.backup, datetime.now(timezone.utc).date(), s.backup_keep):
                db.cleanup()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Сбой в расписании — продолжаю со следующей минуты")
