"""Логика автоответчика: правила → Claude → менеджер."""

from __future__ import annotations

import asyncio
import logging
from html import escape
from typing import Awaitable, Callable, Protocol

from .brain import Brain, Decision
from .config import ResponderSettings, load_business_profile, load_faq
from .db import DB
from .rules import Rule, find_phone, find_rule, load_phone_reply, load_rules
from .webhook import Comment, DirectMessage

log = logging.getLogger(__name__)

Buttons = list[list[tuple[str, str]]]
Notify = Callable[[str, Buttons], Awaitable[None]]


class IG(Protocol):
    async def send_dm(self, user_id: str, text: str) -> list[str]: ...
    async def private_reply(self, comment_id: str, text: str) -> list[str]: ...
    async def reply_comment(self, comment_id: str, text: str) -> str: ...
    async def username(self, user_id: str) -> str: ...


def rules_summary(rules: list[Rule]) -> str:
    out = []
    for r in rules:
        out.append(f"- «{r.name}» (слова: {', '.join(r.keywords)})")
        if r.comment_reply:
            variants = r.comment_reply if isinstance(r.comment_reply, list) else [r.comment_reply]
            out.append(f"  Ответ под комментарием: {' | '.join(variants)}")
        if r.dm:
            out.append(f"  Ответ в директ: {r.dm}")
    return "\n".join(out)


def _q(text: str, n: int = 700) -> str:
    text = text if len(text) <= n else text[:n] + "…"
    return escape(text)


class Responder:
    def __init__(self, settings: ResponderSettings, db: DB, ig: IG, notify: Notify, brain: Brain | None = None):
        self.s = settings
        self.db = db
        self.ig = ig
        self.notify = notify
        self.rules: list[Rule] = []
        self.brain = brain
        self._pending: dict[str, list[DirectMessage]] = {}
        self._timers: dict[str, asyncio.Task] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._delayed: dict[str, asyncio.Task] = {}  # отложенные ответы по кодовым словам
        self.echo_delay = 3.0  # сек: даём боту записать id своего сообщения до прихода эха
        self.reload()

    def reload(self) -> int:
        self.rules = load_rules(self.s.rules_path)
        self.phone_reply = load_phone_reply(self.s.rules_path)
        if self.brain:
            self.brain.update_knowledge(load_business_profile(), load_faq(self.s.faq_path), rules_summary(self.rules))
        return len(self.rules)

    @property
    def enabled(self) -> bool:
        return self.db.get_flag("enabled", True)

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _name(self, user_id: str, known: str = "") -> str:
        if known:
            self.db.set_username(user_id, known)
            return known
        name = self.db.username(user_id)
        if not name:
            name = await self.ig.username(user_id)
            self.db.set_username(user_id, name)
        return name

    # ------------------------------------------------------------------ вход
    async def handle(self, events: list[DirectMessage | Comment]) -> None:
        for ev in events:
            try:
                if isinstance(ev, DirectMessage):
                    await self.on_dm(ev)
                else:
                    await self.on_comment(ev)
            except Exception:
                log.exception("event failed: %r", ev)

    # ------------------------------------------------------------------ директ
    async def on_dm(self, ev: DirectMessage) -> None:
        if ev.is_echo:
            return await self._on_echo(ev)
        if ev.mid and not self.db.mark_seen(f"in:{ev.mid}"):
            return  # повтор вебхука
        self._pending.setdefault(ev.user_id, []).append(ev)
        if (t := self._timers.get(ev.user_id)) is not None:
            t.cancel()
        # Люди часто пишут несколькими сообщениями подряд — ждём паузу и отвечаем на всё сразу.
        self._timers[ev.user_id] = asyncio.create_task(self._flush_later(ev.user_id))

    async def _flush_later(self, user_id: str) -> None:
        try:
            await asyncio.sleep(self.s.debounce_seconds)
        except asyncio.CancelledError:
            return
        self._timers.pop(user_id, None)
        batch = self._pending.pop(user_id, [])
        if not batch:
            return
        async with self._lock(user_id):
            try:
                await self._process_dm(user_id, batch)
            except Exception as e:
                log.exception("dm processing failed")
                await self.notify(f"⚠️ Ошибка при ответе в директ: {escape(type(e).__name__)}: {_q(str(e), 300)}", [])

    def _lead_card(self, source: str, user_id: str, name: str, phone: str) -> str:
        """Заявка в том же виде, что заявки с сайта: имя, телефон, направление, комментарий."""
        last = self.db.last_rule(user_id) if user_id else ""
        direction = next((r.direction or r.name for r in self.rules if r.name == last), last)
        texts = [r["text"] for r in self.db.history(user_id, 10) if r["author"] == "client"][-3:] if user_id else []
        who = f'<a href="https://instagram.com/{escape(name)}">@{escape(name)}</a>' if name else "—"
        lines = [f"📸 <b>Новая заявка из Instagram ({source})</b>", "",
                 f"Имя: {who}", f"Телефон: {escape(phone)}"]
        if direction:
            lines.append(f"Направление: {escape(direction)}")
        if texts:
            lines += ["", f"Комментарий: {_q(' / '.join(texts), 500)}"]
        return "\n".join(lines)

    async def _delayed_dm(self, user_id: str, rule: Rule, head: str, name: str) -> None:
        try:
            await asyncio.sleep(rule.dm_delay)
        except asyncio.CancelledError:
            return
        self._delayed.pop(user_id, None)
        async with self._lock(user_id):
            if not self.enabled or self.db.is_human(user_id):
                return
            try:
                await self._send_dm(user_id, rule.dm)
            except Exception as e:
                log.exception("delayed dm failed")
                return await self.notify(f"{head}\n\n⚠️ Не удалось отправить ответ: {_q(str(e), 300)}",
                                         self._dm_buttons(user_id, name, False))
            if rule.notify or self.s.notify_all:
                mark = "🔥 Заявка" if rule.notify else "✅ Ответ"
                await self.notify(f"{head}\n\n{mark} по слову «{escape(rule.name)}»: через {rule.dm_delay:g} с бот "
                                  "попросил номер телефона.", self._dm_buttons(user_id, name, False))

    async def _on_echo(self, ev: DirectMessage) -> None:
        await asyncio.sleep(self.echo_delay)
        if not ev.mid or self.db.is_seen(f"out:{ev.mid}") or not self.db.mark_seen(f"echo:{ev.mid}"):
            return
        if ev.text and ev.text.strip() in {t.strip() for t in self.db.recent_outgoing(ev.user_id)}:
            return  # это наш же ответ (бота или менеджера из Telegram)
        # Сообщение с нашего аккаунта, но не от бота — значит, ответил человек из приложения Instagram.
        self.db.add_message(ev.user_id, "dm", "manager", ev.text or "[вложение]")
        self.db.set_human(ev.user_id, self.s.human_pause_hours)

    async def _send_dm(self, user_id: str, text: str, author: str = "bot") -> None:
        for mid in await self.ig.send_dm(user_id, text):
            if mid:
                self.db.mark_seen(f"out:{mid}")
        self.db.add_message(user_id, "dm", author, text)

    def _dm_buttons(self, user_id: str, username: str, human: bool) -> Buttons:
        link = self.db.add_link("dm", user_id, user_id, username)
        second = ("🤖 Вернуть боту", f"bot:{user_id}") if human else ("✋ Забрать диалог", f"hum:{user_id}")
        return [[("✍️ Ответить", f"rep:{link}"), second]]

    async def _process_dm(self, user_id: str, batch: list[DirectMessage]) -> None:
        text = "\n".join(m.text for m in batch if m.text).strip()
        has_attachment = any(m.has_attachment for m in batch)
        history = [(r["author"], r["text"]) for r in self.db.history(user_id)]
        self.db.add_message(user_id, "dm", "client", text or "[вложение]")
        name = await self._name(user_id)
        who = f"@{escape(name)}" if name else f"id {escape(user_id)}"
        head = f"💬 <b>Директ от {who}</b>\n«{_q(text or '[вложение без текста]')}»"

        if not self.enabled:
            return
        phone = find_phone(text)
        if self.db.is_human(user_id):
            extra = f"\n📞 Номер: <b>{escape(phone)}</b>" if phone else ""
            return await self.notify(head + extra + "\n\n👤 Диалог ведёт менеджер.", self._dm_buttons(user_id, name, True))
        if not text:
            return await self.notify(head + "\n\nФото/видео/стикер без текста — бот не отвечает.",
                                     self._dm_buttons(user_id, name, False))

        if phone:
            # Клиент оставил номер: благодарим, передаём менеджеру, бот дальше молчит.
            if (t := self._delayed.pop(user_id, None)) is not None:
                t.cancel()
            await self._send_dm(user_id, self.phone_reply)
            self.db.set_human(user_id, self.s.human_pause_hours)
            msg = self._lead_card("директ", user_id, name, phone)
            msg += "\n\n<i>Бот поблагодарил и сказал, что менеджер свяжется. Дальше диалог ваш.</i>"
            return await self.notify(msg, self._dm_buttons(user_id, name, True))

        if user_id in self._delayed:
            return  # уже ждём, чтобы ответить по кодовому слову — этот ответ покроет и новое сообщение

        rule = find_rule(self.rules, text, "messages")
        if rule and rule.dm and rule.dm_delay > 0 \
                and not self.db.rule_sent_recently(user_id, rule.name, self.s.rule_repeat_hours):
            self.db.mark_rule_sent(user_id, rule.name)
            self._delayed[user_id] = asyncio.create_task(self._delayed_dm(user_id, rule, head, name))
            return
        if rule and rule.dm and not self.db.rule_sent_recently(user_id, rule.name, self.s.rule_repeat_hours):
            await self._send_dm(user_id, rule.dm)
            self.db.mark_rule_sent(user_id, rule.name)
            if rule.notify or self.s.notify_all:
                mark = "🔥 Заявка" if rule.notify else "✅ Ответ"
                await self.notify(f"{head}\n\n{mark} по правилу «{escape(rule.name)}»: бот отправил стандартный ответ.",
                                  self._dm_buttons(user_id, name, False))
            return

        if not self.brain:
            return await self.notify(head + "\n\n⚠️ Готового ответа нет — ответьте клиенту.",
                                     self._dm_buttons(user_id, name, False))

        d: Decision = await self.brain.decide("dm", text, history)
        if d.reply and d.action != "ignore":
            await self._send_dm(user_id, d.reply)
        if d.action == "handoff":
            self.db.set_human(user_id, self.s.human_pause_hours)
            msg = f"{head}\n\n🙋 <b>Нужен менеджер</b>: {_q(d.handoff_reason or 'без пояснения', 500)}"
            if d.reply:
                msg += f"\n\n🤖 Бот ответил: «{_q(d.reply, 400)}»"
            msg += f"\n\nБот молчит в этом диалоге {self.s.human_pause_hours:g} ч или до кнопки «Вернуть боту»."
            await self.notify(msg, self._dm_buttons(user_id, name, True))
        elif self.s.notify_all and d.reply:
            await self.notify(f"{head}\n\n🤖 Бот ответил: «{_q(d.reply, 400)}»", self._dm_buttons(user_id, name, False))

    # ------------------------------------------------------------------ комментарии
    async def on_comment(self, ev: Comment) -> None:
        if not ev.comment_id or not self.db.mark_seen(f"comment:{ev.comment_id}"):
            return
        if not self.enabled or not ev.text:
            return
        async with self._lock(ev.user_id or ev.comment_id):
            try:
                await self._process_comment(ev)
            except Exception as e:
                log.exception("comment processing failed")
                await self.notify(f"⚠️ Ошибка при ответе на комментарий @{escape(ev.username)}: "
                                  f"{escape(type(e).__name__)}: {_q(str(e), 300)}", [])

    async def _process_comment(self, ev: Comment) -> None:
        name = await self._name(ev.user_id, ev.username) if ev.user_id else ev.username
        self.db.add_message(ev.user_id, "comment", "client", ev.text)
        head = f"🗨 <b>Комментарий @{escape(name or '?')}</b>\n«{_q(ev.text)}»"
        link = self.db.add_link("comment", ev.comment_id, ev.user_id, name)
        buttons: Buttons = [[("✍️ Ответить под комментарием", f"rep:{link}")]]
        if ev.user_id:
            buttons[0].append(("💬 Написать в директ", f"rpd:{link}"))

        phone = find_phone(ev.text)
        if phone:
            reply = self.phone_reply
            await self.ig.reply_comment(ev.comment_id, reply)
            self.db.add_message(ev.user_id, "comment", "bot", reply)
            msg = self._lead_card("комментарий", ev.user_id, name, phone)
            msg += "\n\n<i>Номер виден всем — при желании скройте комментарий.</i>"
            return await self.notify(msg, buttons)

        rule = find_rule(self.rules, ev.text, "comments")
        if rule:
            done = []
            if reply := rule.comment_text():
                await self.ig.reply_comment(ev.comment_id, reply)
                self.db.add_message(ev.user_id, "comment", "bot", reply)
                done.append("ответ под комментарием")
            if rule.dm and not self.db.rule_sent_recently(ev.user_id, rule.name, self.s.rule_repeat_hours):
                for mid in await self.ig.private_reply(ev.comment_id, rule.dm):
                    if mid:
                        self.db.mark_seen(f"out:{mid}")
                self.db.add_message(ev.user_id, "dm", "bot", rule.dm)
                self.db.mark_rule_sent(ev.user_id, rule.name)
                done.append("сообщение в директ")
            if rule.notify or self.s.notify_all:
                mark = "🔥 Заявка" if rule.notify else "✅ Ответ"
                await self.notify(f"{head}\n\n{mark} по правилу «{escape(rule.name)}»: "
                                  f"{', '.join(done) or 'уже отвечали недавно'}.", buttons)
            return

        if not self.brain:
            if "?" in ev.text:
                await self.notify(head + "\n\n⚠️ Вопрос без подходящего правила — ответьте вручную.", buttons)
            return

        history = [(r["author"], r["text"]) for r in self.db.history(ev.user_id)][:-1]
        d = await self.brain.decide("comment", ev.text, history, "ответ на другой комментарий" if ev.parent_id else "")
        if d.action == "ignore":
            return
        if d.reply:
            await self.ig.reply_comment(ev.comment_id, d.reply)
            self.db.add_message(ev.user_id, "comment", "bot", d.reply)
        if d.private_reply and ev.user_id:
            for mid in await self.ig.private_reply(ev.comment_id, d.private_reply):
                if mid:
                    self.db.mark_seen(f"out:{mid}")
            self.db.add_message(ev.user_id, "dm", "bot", d.private_reply)
        if d.action == "handoff" or self.s.notify_all:
            msg = head
            if d.action == "handoff":
                msg += f"\n\n🙋 <b>Нужен менеджер</b>: {_q(d.handoff_reason or 'без пояснения', 500)}"
            if d.reply:
                msg += f"\n\n🤖 Ответ под комментарием: «{_q(d.reply, 300)}»"
            if d.private_reply:
                msg += f"\n🤖 В директ: «{_q(d.private_reply, 300)}»"
            await self.notify(msg, buttons)

    # ------------------------------------------------------------------ ответы менеджера из Telegram
    async def manager_reply(self, link_id: int, text: str, via_dm: bool = False) -> str:
        link = self.db.link(link_id)
        if not link:
            return "Не нашёл, кому отвечать."
        who = f"@{link['username']}" if link["username"] else "клиенту"
        if link["kind"] == "dm":
            await self._send_dm(link["user_id"], text, "manager")
            self.db.set_human(link["user_id"], self.s.human_pause_hours)
            return f"Отправил {who} в директ. Бот молчит в этом диалоге {self.s.human_pause_hours:g} ч."
        if via_dm:
            # Приватный ответ на комментарий (Instagram разрешает один раз на комментарий),
            # дальше — обычный директ, если клиент ответил.
            if self.db.mark_seen(f"private:{link['target_id']}"):
                mids = await self.ig.private_reply(link["target_id"], text)
                for mid in mids:
                    if mid:
                        self.db.mark_seen(f"out:{mid}")
                self.db.add_message(link["user_id"], "dm", "manager", text)
            else:
                await self._send_dm(link["user_id"], text, "manager")
            self.db.set_human(link["user_id"], self.s.human_pause_hours)
            return f"Отправил {who} в директ."
        await self.ig.reply_comment(link["target_id"], text)
        self.db.add_message(link["user_id"], "comment", "manager", text)
        return f"Ответил {who} под комментарием."
