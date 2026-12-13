"""Запуск: веб-сервер для вебхуков Instagram + Telegram-бот для менеджеров."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from html import escape

from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from .brain import Brain
from .config import ResponderSettings
from .db import DB
from .instagram import InstagramClient
from .poller import InstagramPoller
from .service import Buttons, Responder
from .webhook import parse_events, verify_signature

log = logging.getLogger(__name__)

HELP = """<b>Welcome Travel · автоответчик Instagram</b>

Отвечаю на директ и комментарии:
1. Если в тексте есть слово из <code>replies.yaml</code> («цена», «+», «хочу»…) — сразу отправляю готовый ответ.
2. Если клиент прислал номер — благодарю и присылаю заявку сюда.
3. Иначе {ai}.
4. Сложные случаи и горячие заявки присылаю сюда. Кнопка «✍️ Ответить» — следующее ваше сообщение уйдёт клиенту.

/rules — список правил
/reload — перечитать replies.yaml и faq.md после правки
/off — выключить автоответы · /on — включить
/status — состояние
/cancel — отменить ответ клиенту"""


class ManagerBot:
    def __init__(self, s: ResponderSettings):
        self.s = s
        self.app = Application.builder().token(s.telegram_token).build()
        self.responder: Responder | None = None

    def allowed(self, update: Update) -> bool:
        return bool(update.effective_chat and update.effective_chat.id in self.s.manager_chat_ids)

    async def notify(self, text: str, buttons: Buttons) -> None:
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(l, callback_data=d) for l, d in row] for row in buttons]) \
            if buttons else None
        for cid in self.s.manager_chat_ids:
            try:
                await self.app.bot.send_message(cid, text, parse_mode=ParseMode.HTML, reply_markup=markup,
                                                disable_web_page_preview=True)
            except Exception:
                log.exception("telegram notify failed")

    # --- команды ---
    async def cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(update):
            return await update.message.reply_text(
                f"Доступ закрыт. ID этого чата: {update.effective_chat.id}\n"
                "Добавьте его в RESPONDER_CHAT_IDS в .env и перезапустите бота.")
        ai = "отвечает Claude по faq.md, а если не уверен — зовёт менеджера" if self.responder.brain \
            else "пересылаю сообщение менеджеру (ИИ-ответы выключены)"
        await update.message.reply_text(HELP.format(ai=ai), parse_mode=ParseMode.HTML)

    async def cmd_rules(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(update):
            return
        rules = self.responder.rules
        if not rules:
            return await update.message.reply_text("Правил нет. Заполните replies.yaml и отправьте /reload")
        lines = ["<b>Правила автоответов</b> (проверяются сверху вниз)"]
        for r in rules:
            where = {"comments": "только комментарии", "messages": "только директ"}.get(r.channels[0]) \
                if len(r.channels) == 1 else "комментарии и директ"
            lines.append(f"\n<b>{escape(r.name)}</b> · {where}{' · 🔥 уведомлять' if r.notify else ''}\n"
                         f"Слова: {escape(', '.join(r.keywords))}")
        await update.message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)

    async def cmd_reload(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(update):
            return
        try:
            n = self.responder.reload()
        except Exception as e:
            return await update.message.reply_text(f"Ошибка в replies.yaml: {e}")
        await update.message.reply_text(f"Перечитал: правил — {n}, FAQ обновлён.")

    async def cmd_on(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if self.allowed(update):
            self.responder.db.set_flag("enabled", True)
            await update.message.reply_text("✅ Автоответы включены.")

    async def cmd_off(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if self.allowed(update):
            self.responder.db.set_flag("enabled", False)
            await update.message.reply_text("⏸ Автоответы выключены. Включить: /on")

    async def cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(update):
            return
        r = self.responder
        await update.message.reply_text(
            f"Автоответы: {'включены' if r.enabled else 'выключены'}\n"
            f"Правил: {len(r.rules)}\n"
            f"Ответы Claude: {'да, ' + self.s.claude_model if r.brain else 'выключены'}\n"
            + (f"Instagram: вебхук {self.s.webhook_path}" if self.s.ig_mode == "webhook"
               else f"Instagram: опрос каждые {self.s.poll_interval:g} с"
               + (f", последний: {hb.read_text()[11:19]} UTC" if (hb := self.s.db_path.parent / "heartbeat").exists() else "")))

    async def cmd_cancel(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        ctx.user_data.pop("reply_to", None)
        await update.message.reply_text("Отменено.")

    # --- кнопки и ответы менеджера ---
    async def on_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if not self.allowed(update):
            return await q.answer("Доступ закрыт")
        action, _, arg = q.data.partition(":")
        db = self.responder.db
        if action in ("rep", "rpd"):
            ctx.user_data["reply_to"] = (int(arg), action == "rpd")
            link = db.link(int(arg))
            who = f"@{link['username']}" if link and link["username"] else "клиенту"
            where = "под комментарием" if link and link["kind"] == "comment" and action == "rep" else "в директ"
            await q.answer()
            await q.message.reply_text(f"Напишите ответ {who} ({where}) одним сообщением. /cancel — отменить")
        elif action == "bot":
            db.set_human(arg, None)
            await q.answer("Бот снова отвечает в этом диалоге")
            await q.message.reply_text("🤖 Диалог возвращён боту.")
        elif action == "hum":
            db.set_human(arg, self.s.human_pause_hours)
            await q.answer("Бот не будет отвечать в этом диалоге")
            await q.message.reply_text(f"✋ Диалог за вами: бот молчит {self.s.human_pause_hours:g} ч.")
        else:
            await q.answer()

    async def on_text(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.allowed(update):
            return
        target = ctx.user_data.pop("reply_to", None)
        if not target:
            return await update.message.reply_text("Чтобы ответить клиенту, нажмите «✍️ Ответить» под его сообщением. /help")
        link_id, via_dm = target
        try:
            result = await self.responder.manager_reply(link_id, update.message.text, via_dm)
        except Exception as e:
            log.exception("manager reply failed")
            result = (f"Не удалось отправить: {e}\n\nInstagram разрешает писать в директ в течение 24 ч после "
                      "последнего сообщения клиента. Если окно закрыто — ответьте из приложения Instagram.")
        await update.message.reply_text(result)

    def register(self) -> None:
        a = self.app
        a.add_handler(CommandHandler(["start", "help"], self.cmd_start))
        a.add_handler(CommandHandler("rules", self.cmd_rules))
        a.add_handler(CommandHandler("reload", self.cmd_reload))
        a.add_handler(CommandHandler("on", self.cmd_on))
        a.add_handler(CommandHandler("off", self.cmd_off))
        a.add_handler(CommandHandler("status", self.cmd_status))
        a.add_handler(CommandHandler("cancel", self.cmd_cancel))
        a.add_handler(CallbackQueryHandler(self.on_button))
        a.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))


def make_web_app(s: ResponderSettings, responder: Responder) -> web.Application:
    tasks: set[asyncio.Task] = set()

    async def verify(request: web.Request) -> web.Response:
        q = request.query
        if q.get("hub.mode") == "subscribe" and s.verify_token and q.get("hub.verify_token") == s.verify_token:
            return web.Response(text=q.get("hub.challenge", ""))
        return web.Response(status=403, text="forbidden")

    async def receive(request: web.Request) -> web.Response:
        body = await request.read()
        if not verify_signature(s.app_secret, body, request.headers.get("X-Hub-Signature-256")):
            log.warning("webhook: bad signature")
            return web.Response(status=403, text="bad signature")
        try:
            payload = json.loads(body)
        except ValueError:
            return web.Response(status=400, text="bad json")
        events = parse_events(payload, s.ig_user_id)
        if events:
            # Meta ждёт ответ быстро — обрабатываем в фоне.
            t = asyncio.create_task(responder.handle(events))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
        return web.Response(text="ok")

    async def health(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get(s.webhook_path, verify)
    app.router.add_post(s.webhook_path, receive)
    app.router.add_get("/health", health)
    return app


async def run(s: ResponderSettings) -> None:
    bot = ManagerBot(s)
    db = DB(s.db_path)
    ig = InstagramClient(s.page_id, s.page_token, s.graph_api_version)
    brain = None
    if s.ai_replies:
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            brain = Brain(s.claude_model, s.ai_effort, "", "", "")
        else:
            log.warning("ANTHROPIC_API_KEY не задан — ИИ-ответы выключены, работают только правила.")
    responder = Responder(s, db, ig, bot.notify, brain)
    bot.responder = responder
    bot.register()

    runner = None
    poll_task = None
    async with bot.app:
        await bot.app.start()
        await bot.app.updater.start_polling()   # Telegram: long polling, порт не нужен
        if s.ig_mode == "webhook":
            runner = web.AppRunner(make_web_app(s, responder))
            await runner.setup()
            await web.TCPSite(runner, s.host, s.port).start()
            log.info("Instagram: вебхук http://%s:%s%s", s.host, s.port, s.webhook_path)
        else:
            poller = InstagramPoller(ig, db, responder, s.ig_user_id, s.poll_interval, bot.notify,
                                     heartbeat=s.db_path.parent / "heartbeat")
            poll_task = asyncio.create_task(poller.run())
        log.info("Бот запущен · правил: %s · Claude: %s", len(responder.rules), "да" if brain else "нет")
        try:
            if poll_task:
                await poll_task
            else:
                await asyncio.Event().wait()
        finally:
            if poll_task:
                poll_task.cancel()
            await bot.app.updater.stop()
            await bot.app.stop()
            if runner:
                await runner.cleanup()
            await ig.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = ResponderSettings()
    need = [("RESPONDER_BOT_TOKEN", s.telegram_token), ("IG_PAGE_ACCESS_TOKEN", s.page_token),
            ("IG_USER_ID", s.ig_user_id)]
    if s.ig_mode == "webhook":
        need.append(("WEBHOOK_VERIFY_TOKEN", s.verify_token))
    missing = [n for n, v in need if not v]
    if missing:
        raise SystemExit("Не заданы в .env: " + ", ".join(missing))
    if s.ig_mode == "webhook" and not s.app_secret:
        log.warning("META_APP_SECRET пуст — подпись вебхуков не проверяется. Не оставляйте так на сервере.")
    if not s.manager_chat_ids:
        log.warning("RESPONDER_CHAT_IDS пуст: уведомления менеджерам не будут приходить. Напишите боту /start, чтобы узнать ID.")
    try:
        asyncio.run(run(s))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
