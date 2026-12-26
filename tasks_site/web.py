"""Сайт и API: вход, данные, голос, уведомления, выгрузка и загрузка."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from aiohttp import web

from . import mail, push, reminders, transfer
from . import security as S
from . import tasks as T
from . import voice as V
from .config import Settings
from .db import DB, Conflict

log = logging.getLogger(__name__)

STATIC = Path(__file__).resolve().parent / "static"
SESSION_DAYS = 30
MAX_AUDIO = 10 * 1024 * 1024
QUARTER = 15 * 60
HOUR = 3600
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(self)",
}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class Fail(Exception):
    """Отказ словами: его текст увидит человек."""

    def __init__(self, status: int, message: str, **extra: Any):
        self.status, self.body = status, {"error": message, **extra}


def ok(status: int = 200, **body: Any) -> web.Response:
    return web.json_response({"ok": True, **body}, status=status)


class Site:
    def __init__(self, s: Settings, db: DB):
        self.s, self.db, self.limit = s, db, S.Limiter()

    # --- общее ---
    def ip(self, r: web.Request) -> str:
        if self.s.trust_proxy:
            # Крайний правый адрес дописывает наш прокси; левее — что угодно от посетителя.
            forwarded = r.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
            if forwarded:
                return forwarded
        return r.remote or "?"

    def throttle(self, key: str, limit: int, window: float) -> None:
        if not self.limit.allow(key, limit, window):
            raise Fail(429, "Слишком много попыток. Подождите немного и попробуйте снова.")

    async def body(self, r: web.Request) -> dict[str, Any]:
        try:
            data = await r.json()
        except (ValueError, UnicodeDecodeError):
            raise Fail(400, "Неверный запрос")
        if not isinstance(data, dict):
            raise Fail(400, "Неверный запрос")
        return data

    def session(self, r: web.Request) -> tuple[int, str, int] | None:
        """(человек, отпечаток сессии, до какого времени)."""
        token = r.cookies.get(self.s.cookie, "")
        if not token:
            return None
        sid = S.digest(self.s.secret_key, "session", token)
        row = self.db.one("SELECT user_id, expires_at FROM sessions WHERE id=?", sid)
        if not row or row["expires_at"] < time.time():
            return None
        return row["user_id"], sid, row["expires_at"]

    def user_id(self, r: web.Request) -> int:
        found = self.session(r)
        if not found:
            raise Fail(401, "Войдите в аккаунт")
        return found[0]

    def start_session(self, response: web.StreamResponse, user_id: int) -> None:
        token = S.new_token()
        self.db.run(
            "INSERT INTO sessions(id, user_id, expires_at) VALUES (?,?,?)",
            S.digest(self.s.secret_key, "session", token), user_id, int(time.time()) + SESSION_DAYS * 86400,
        )
        self.set_cookie(response, token)

    def set_cookie(self, response: web.StreamResponse, token: str) -> None:
        response.set_cookie(
            self.s.cookie, token, max_age=SESSION_DAYS * 86400, httponly=True,
            secure=self.s.secure, samesite="Lax", path="/",
        )

    def make_token(self, user_id: int, kind: str, seconds: int) -> str:
        token = S.new_token()
        with self.db.tx() as c:
            c.execute("DELETE FROM tokens WHERE user_id=? AND kind=?", (user_id, kind))
            c.execute(
                "INSERT INTO tokens(token_hash, user_id, kind, expires_at) VALUES (?,?,?,?)",
                (S.digest(self.s.secret_key, kind, token), user_id, kind, int(time.time()) + seconds),
            )
        return token

    def use_token(self, token: object, kind: str) -> int | None:
        """Ссылка срабатывает один раз: гасит её тот же запрос, что и проверяет."""
        if not isinstance(token, str) or not token:
            return None
        hashed, now = S.digest(self.s.secret_key, kind, token), int(time.time())
        if not self.db.run(
            "UPDATE tokens SET used_at=? WHERE token_hash=? AND kind=? AND used_at IS NULL AND expires_at>=?",
            now, hashed, kind, now,
        ):
            return None
        return self.db.one("SELECT user_id FROM tokens WHERE token_hash=?", hashed)["user_id"]

    def zone(self, raw: object) -> str:
        if isinstance(raw, str) and 0 < len(raw) <= 64:
            try:
                ZoneInfo(raw)
                return raw
            except (ZoneInfoNotFoundError, ValueError, OSError):
                pass
        return self.s.timezone

    def signup_open(self) -> bool:
        return self.s.allow_signup or self.nobody_yet()

    def nobody_yet(self) -> bool:
        return not self.db.one("SELECT 1 FROM users LIMIT 1")

    def later(self, r: web.Request, job: Awaitable[None]) -> None:
        """Письмо — после ответа: по его времени не должно быть видно, есть ли такой email."""
        async def run() -> None:
            try:
                await job
            except mail.MailError:
                pass  # уже в логе

        jobs: set = r.app[JOBS]
        task = asyncio.create_task(run())
        jobs.add(task)
        task.add_done_callback(jobs.discard)

    # --- страницы ---
    def page(self, name: str) -> web.FileResponse:
        return web.FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})

    async def index(self, r: web.Request) -> web.StreamResponse:
        found = self.session(r)
        response = self.page("index.html" if found else "login.html")
        response.headers["Cache-Control"] = "no-store"
        if found and found[2] - time.time() < (SESSION_DAYS - 1) * 86400:
            # Пользуется каждый день — выкидывать раз в месяц незачем.
            self.db.run("UPDATE sessions SET expires_at=? WHERE id=?",
                        int(time.time()) + SESSION_DAYS * 86400, found[1])
            self.set_cookie(response, r.cookies[self.s.cookie])
        return response

    async def link_page(self, r: web.Request) -> web.StreamResponse:
        """/reset и /verify: сам токен после # — на сервер и в логи адрес с ним не попадает."""
        return self.page("login.html")

    async def root_file(self, r: web.Request) -> web.StreamResponse:
        name = {"/favicon.ico": "icons/icon-192.png"}.get(r.path, r.path[1:])
        response = self.page(name)
        if name.endswith(".webmanifest"):
            response.content_type = "application/manifest+json"
        return response

    async def health(self, r: web.Request) -> web.StreamResponse:
        self.db.one("SELECT 1")
        return web.Response(text="ok")

    async def options(self, r: web.Request) -> web.Response:
        """Что показать на экране входа."""
        return web.json_response({"google": self.s.google, "mail": self.s.mail, "signup": self.signup_open(),
                                  "first": self.nobody_yet()})

    # --- вход ---
    async def register(self, r: web.Request) -> web.StreamResponse:
        data = await self.body(r)
        email = S.normal_email(data.get("email"))
        if not email:
            raise Fail(400, "Проверьте email")
        problem = S.password_problem(data.get("password"))
        if problem:
            raise Fail(400, problem)
        self.throttle(f"register:{self.ip(r)}", 10, HOUR)
        if not self.signup_open():
            raise Fail(403, "Регистрация закрыта")
        name = str(data.get("name") or "").strip()[:60]
        hashed = await S.hash_password(data["password"])
        old = self.db.user_by_email(email)
        if old and not self.s.mail:
            raise Fail(409, "Такой email уже зарегистрирован — войдите")
        if old and old["email_verified"]:
            # Не говорим об этом вслух: письмо увидит только хозяин адреса.
            self.later(r, mail.send(self.s, email, "Вход в «Мои задачи»", mail.layout(
                "У вас уже есть аккаунт", ["Кто-то пытался зарегистрироваться с вашим email.",
                                           "Если это вы — просто войдите. Забыли пароль — его можно сбросить."],
                ("Открыть сайт", self.s.app_url + "/"))))
            return ok(201, verify=True)
        if old:
            self.db.run("UPDATE users SET password_hash=?, name=? WHERE id=?", hashed, name, old["id"])
            user_id: int | None = old["id"]
        else:
            user_id = self.db.create_user(email, name, self.zone(data.get("timezone")), password_hash=hashed,
                                          only_first=not self.s.allow_signup)
            if user_id is None:
                raise Fail(403, "Регистрация закрыта")
        if not self.s.mail:
            # Писем нет — подтверждать нечем: входим сразу, email остаётся неподтверждённым.
            response = ok(201, verify=False)
            self.start_session(response, user_id)
            return response
        self.later(r, self.send_verify(user_id, email))
        return ok(201, verify=True)

    async def send_verify(self, user_id: int, email: str) -> None:
        token = self.make_token(user_id, "verify", 3 * 86400)
        await mail.send(self.s, email, "Подтвердите email — «Мои задачи»", mail.layout(
            "Подтвердите email", ["Нажмите кнопку, и можно будет войти. Ссылка действует 3 дня.",
                                  "Если вы не регистрировались, ничего не делайте."],
            ("Подтвердить", f"{self.s.app_url}/verify#{token}")))

    async def verify(self, r: web.Request) -> web.StreamResponse:
        self.throttle(f"token:{self.ip(r)}", 30, QUARTER)
        user_id = self.use_token((await self.body(r)).get("token"), "verify")
        if not user_id:
            raise Fail(400, "Ссылка устарела или уже сработала. Попробуйте войти.")
        self.db.run("UPDATE users SET email_verified=1 WHERE id=?", user_id)
        return ok()

    async def login(self, r: web.Request) -> web.StreamResponse:
        data = await self.body(r)
        email, password = S.normal_email(data.get("email")), data.get("password")
        ip_key = f"login:{self.ip(r)}"
        self.throttle(ip_key, 10, QUARTER)
        # Второй счётчик — на случай перебора одного аккаунта со многих адресов.
        self.throttle(f"login-email:{email}", 50, QUARTER)
        user = self.db.user_by_email(email) if email else None
        good = await S.check_password(
            user["password_hash"] if user else None,
            password if isinstance(password, str) and len(password) <= S.MAX_PASSWORD else "",
        )
        if not user or not good:
            raise Fail(401, "Неверный email или пароль")
        self.limit.reset(ip_key)
        if self.s.mail and not user["email_verified"]:
            if self.limit.allow(f"verify:{user['id']}", 3, HOUR):
                self.later(r, self.send_verify(user["id"], user["email"]))
            raise Fail(403, "Подтвердите email: мы отправили письмо со ссылкой")
        response = ok()
        self.start_session(response, user["id"])
        return response

    async def logout(self, r: web.Request) -> web.StreamResponse:
        found = self.session(r)
        if found:
            self.db.run("DELETE FROM sessions WHERE id=?", found[1])
            endpoint = (await self.body(r)).get("endpoint")
            if isinstance(endpoint, str):  # вышли — уведомления на это устройство не нужны
                self.db.run("DELETE FROM push_subscriptions WHERE endpoint=? AND user_id=?", endpoint, found[0])
        response = ok()
        response.del_cookie(self.s.cookie, path="/", secure=self.s.secure, httponly=True, samesite="Lax")
        return response

    async def forgot(self, r: web.Request) -> web.StreamResponse:
        email = S.normal_email((await self.body(r)).get("email"))
        if not self.s.mail:
            raise Fail(503, "Письма ещё не подключены, сбросить пароль по email нельзя")
        self.throttle(f"forgot:{self.ip(r)}", 10, HOUR)
        user = self.db.user_by_email(email) if email else None
        if user and self.limit.allow(f"forgot-email:{email}", 3, HOUR):
            self.later(r, self.send_reset(user["id"], user["email"]))
        return ok()  # всегда одинаково: не выдаём, есть ли такой email

    async def send_reset(self, user_id: int, email: str) -> None:
        token = self.make_token(user_id, "reset", HOUR)
        await mail.send(self.s, email, "Новый пароль — «Мои задачи»", mail.layout(
            "Сброс пароля", ["Нажмите кнопку и придумайте новый пароль. Ссылка действует 1 час и один раз.",
                             "Если вы этого не просили, ничего не делайте: пароль останется прежним."],
            ("Задать новый пароль", f"{self.s.app_url}/reset#{token}")))

    async def reset(self, r: web.Request) -> web.StreamResponse:
        data = await self.body(r)
        problem = S.password_problem(data.get("password"))
        if problem:
            raise Fail(400, problem)
        self.throttle(f"token:{self.ip(r)}", 30, QUARTER)
        hashed = await S.hash_password(data["password"])
        user_id = self.use_token(data.get("token"), "reset")
        if not user_id:
            raise Fail(400, "Ссылка устарела или уже сработала. Запросите новую.")
        with self.db.tx() as c:
            # Письмо дошло — значит, и email подтверждён. Прежние входы закрываем.
            c.execute("UPDATE users SET password_hash=?, email_verified=1 WHERE id=?", (hashed, user_id))
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        response = ok()
        self.start_session(response, user_id)
        return response

    async def change_password(self, r: web.Request) -> web.StreamResponse:
        user = self.db.user(self.user_id(r))
        data = await self.body(r)
        problem = S.password_problem(data.get("password"))
        if problem:
            raise Fail(400, problem)
        await self.confirm(user, data)
        hashed = await S.hash_password(data["password"])
        with self.db.tx() as c:
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, user["id"]))
            c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
        response = ok()
        self.start_session(response, user["id"])  # это устройство остаётся, остальные выходят
        return response

    async def confirm(self, user: Any, data: dict[str, Any]) -> None:
        """Точно хозяин: пароль, а у входа только через Google — свой email буквами."""
        self.throttle(f"confirm:{user['id']}", 10, QUARTER)
        given = data.get("current")
        given = given if isinstance(given, str) and len(given) <= S.MAX_PASSWORD else ""
        if user["password_hash"]:
            if not await S.check_password(user["password_hash"], given):
                raise Fail(403, "Неверный текущий пароль")
        elif given.strip().lower() != user["email"]:
            raise Fail(403, "Впишите свой email для подтверждения")

    # --- Google ---
    async def google(self, r: web.Request) -> web.StreamResponse:
        if not self.s.google:
            raise web.HTTPNotFound()
        state, verifier = S.new_token(), S.new_token()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        response = web.HTTPFound("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": self.s.google_id, "redirect_uri": f"{self.s.app_url}/api/auth/google/callback",
            "response_type": "code", "scope": "openid email profile", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account",
        }))
        response.set_cookie("oauth", f"{state}.{verifier}.{self.zone(r.query.get('tz'))}", max_age=600, httponly=True, secure=self.s.secure,
                            samesite="Lax", path="/api/auth/google")
        raise response

    async def google_profile(self, code: str, verifier: str) -> dict[str, Any]:
        """Данные из id_token. Он получен от Google напрямую по TLS — подпись отдельно не нужна."""
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post("https://oauth2.googleapis.com/token", data={
                "code": code, "client_id": self.s.google_id, "client_secret": self.s.google_secret,
                "redirect_uri": f"{self.s.app_url}/api/auth/google/callback",
                "grant_type": "authorization_code", "code_verifier": verifier,
            })
        r.raise_for_status()
        payload = r.json()["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        if (
            claims.get("aud") != self.s.google_id
            or claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com")
            or claims.get("exp", 0) < time.time()
        ):
            raise ValueError("чужой id_token")
        return claims

    async def google_callback(self, r: web.Request) -> web.StreamResponse:
        if not self.s.google:
            raise web.HTTPNotFound()

        def back(problem: str) -> web.HTTPFound:
            return web.HTTPFound(f"/?problem={problem}")

        self.throttle(f"google:{self.ip(r)}", 30, QUARTER)
        state, verifier, tz = (r.cookies.get("oauth", "").split(".", 2) + ["", ""])[:3]
        code = r.query.get("code", "")
        if not state or not S.same(state, r.query.get("state", "")) or not code:
            raise back("google")
        try:
            claims = await self.google_profile(code, verifier)
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            log.error("Вход через Google: %s", type(e).__name__)
            raise back("google")
        email, sub = S.normal_email(claims.get("email")), str(claims.get("sub") or "")
        if not email or not sub or claims.get("email_verified") is not True:
            raise back("google")
        user = self.db.one("SELECT * FROM users WHERE google_id=?", sub) or self.db.user_by_email(email)
        if user is None:
            user_id = self.db.create_user(
                email, str(claims.get("name") or "")[:60], self.zone(tz), google_id=sub, verified=True,
                only_first=not self.s.allow_signup)
            if user_id is None:
                raise back("closed")
        else:
            user_id = user["id"]
            if user["google_id"] not in (None, sub):
                raise back("google")
            if user["google_id"] is None:
                with self.db.tx() as c:
                    if not user["email_verified"] and self.s.mail:
                        # Аккаунт завёл неизвестно кто и email не подтвердил: его пароль
                        # и входы убираем, иначе он читал бы данные хозяина адреса.
                        c.execute("UPDATE users SET password_hash=NULL WHERE id=?", (user_id,))
                        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
                    c.execute("UPDATE users SET google_id=?, email_verified=1 WHERE id=?", (sub, user_id))
        response = web.HTTPFound("/")
        self.start_session(response, user_id)
        response.del_cookie("oauth", path="/api/auth/google")
        raise response

    # --- профиль и настройки ---
    async def me(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        user = self.db.user(user_id)
        st = self.db.one("SELECT * FROM settings WHERE user_id=?", user_id)
        return web.json_response({
            "id": user_id, "email": user["email"], "name": user["name"],
            "verified": bool(user["email_verified"]), "hasPassword": bool(user["password_hash"]),
            "timezone": st["timezone"], "morning": st["morning_time"], "evening": st["evening_time"],
            "push": bool(st["push_on"]), "mail": bool(st["email_on"]),
            "devices": self.db.one("SELECT count(*) n FROM push_subscriptions WHERE user_id=?", user_id)["n"],
            "can": {"mail": self.s.mail, "voice": V.stt_config() is not None},
            "vapid": self.s.vapid_public,
        })

    async def put_settings(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        data = await self.body(r)
        fields: dict[str, Any] = {}
        if "timezone" in data:
            if self.zone(data["timezone"]) != data["timezone"]:
                raise Fail(400, "Неизвестный часовой пояс")
            fields["timezone"] = data["timezone"]
        for key, column in (("morning", "morning_time"), ("evening", "evening_time")):
            if key in data:
                if not isinstance(data[key], str) or not TIME.fullmatch(data[key]):
                    raise Fail(400, "Время — в виде 09:00")
                fields[column] = data[key]
        for key, column in (("push", "push_on"), ("mail", "email_on")):
            if key in data:
                fields[column] = int(data[key] is True)
        if fields.get("email_on") and not (self.s.mail and self.db.user(user_id)["email_verified"]):
            raise Fail(400, "Письма недоступны: почта не подключена или email не подтверждён")
        with self.db.tx() as c:
            for column, value in fields.items():  # имена столбцов — только из списка выше
                c.execute(f"UPDATE settings SET {column}=? WHERE user_id=?", (value, user_id))
            if isinstance(data.get("name"), str):
                c.execute("UPDATE users SET name=? WHERE id=?", (data["name"].strip()[:60], user_id))
        return ok()

    async def delete_me(self, r: web.Request) -> web.StreamResponse:
        user = self.db.user(self.user_id(r))
        await self.confirm(user, await self.body(r))
        self.db.run("DELETE FROM users WHERE id=?", user["id"])  # остальное — каскадом
        response = ok()
        response.del_cookie(self.s.cookie, path="/", secure=self.s.secure, httponly=True, samesite="Lax")
        return response

    # --- данные ---
    async def get_state(self, r: web.Request) -> web.Response:
        raw, version = self.db.get_raw(self.user_id(r))
        return web.json_response({"data": raw, "version": version})

    async def put_state(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        data = await self.body(r)
        try:
            version = self.db.put_raw(user_id, data["data"], int(data["version"]))
        except Conflict as c:
            return web.json_response({"data": c.data, "version": c.version}, status=409)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise Fail(400, f"Данные не сохранены: {e}")
        return web.json_response({"version": version})

    async def export(self, r: web.Request) -> web.Response:
        state = self.db.get_state(self.user_id(r))
        text = json.dumps({"app": "my-tasks", "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "data": state}, ensure_ascii=False, indent=1)
        return web.Response(text=text, content_type="application/json", headers={
            "Content-Disposition": f'attachment; filename="my-tasks-{date.today().isoformat()}.json"',
            "Cache-Control": "no-store"})

    async def import_(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        data = await self.body(r)
        if data.get("mode") not in ("merge", "replace"):
            raise Fail(400, "Неверный запрос")
        try:
            fresh = transfer.clean(data.get("file"))
            with self.db.edit(user_id, keep_old=True) as state:
                if data["mode"] == "replace":
                    state.clear()
                    state.update(fresh)
                else:
                    transfer.merge(state, fresh)
        except ValueError as e:
            raise Fail(400, str(e))
        return ok(tasks=len(fresh["tasks"]), habits=len(fresh["habits"]), version=self.db.get_raw(user_id)[1])

    async def voice(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        cfg = V.stt_config()
        if not cfg:
            raise Fail(503, "Голос ещё не подключён: на сервере нет ключа распознавания речи")
        self.throttle(f"voice:{user_id}", 60, HOUR)
        audio = await r.read()
        if not audio:
            raise Fail(400, "Пустая запись")
        if len(audio) > MAX_AUDIO:
            raise Fail(413, "Слишком длинная запись — до 2 минут")
        mime = r.content_type or "audio/webm"
        try:
            text = await V.transcribe(audio, V.filename_for(mime), cfg, mime)
        except V.TranscriptionError as e:
            raise Fail(502, f"Не получилось распознать: {e}")
        except httpx.HTTPError:
            raise Fail(502, "Сервис распознавания не отвечает. Попробуйте ещё раз.")
        zone = ZoneInfo(self.db.one("SELECT timezone FROM settings WHERE user_id=?", user_id)["timezone"])
        items = (await V.extract_tasks(text, datetime.now(zone).date()))[:30]
        ids: list[str] = []
        if items:
            try:
                with self.db.edit(user_id) as state:
                    ids = T.add_items(state, [(t, d) for t, d, _ in items], [m for _, _, m in items])
            except ValueError as e:
                raise Fail(400, f"Не сохранено: {e}")
        raw, version = self.db.get_raw(user_id)
        return web.json_response({"text": text, "added": len(ids), "ids": ids, "data": raw, "version": version})

    # --- уведомления ---
    async def subscribe(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        data = await self.body(r)
        keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        p256dh, auth = keys.get("p256dh"), keys.get("auth")
        if not push.allowed_endpoint(data.get("endpoint")) or not all(
            isinstance(k, str) and re.fullmatch(r"[\w=+/-]{10,200}", k) for k in (p256dh, auth)
        ):
            raise Fail(400, "Этот браузер не подходит для уведомлений")
        with self.db.tx() as c:
            # Один браузер — один человек: вошёл другой — подписка переходит к нему.
            c.execute(
                "INSERT INTO push_subscriptions(user_id, endpoint, p256dh, auth, created_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh, "
                "auth=excluded.auth", (user_id, data["endpoint"], p256dh, auth, int(time.time())))
            c.execute("UPDATE settings SET push_on=1 WHERE user_id=?", (user_id,))
            c.execute("DELETE FROM push_subscriptions WHERE user_id=? AND id NOT IN (SELECT id FROM "
                      "push_subscriptions WHERE user_id=? ORDER BY id DESC LIMIT 20)", (user_id, user_id))
        return ok()

    async def unsubscribe_push(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        self.db.run("DELETE FROM push_subscriptions WHERE user_id=? AND endpoint=?",
                    user_id, str((await self.body(r)).get("endpoint")))
        return ok()

    async def test_push(self, r: web.Request) -> web.Response:
        user_id = self.user_id(r)
        self.throttle(f"push-test:{user_id}", 10, HOUR)
        sent = await push.notify(self.s, self.db, user_id, "Мои задачи", "Уведомления работают 👍", "test")
        if not sent:
            raise Fail(502, "Уведомление не ушло. Выключите и включите уведомления на этом устройстве.")
        return ok(sent=sent)

    async def unsubscribe_mail(self, r: web.Request) -> web.Response:
        """Ссылка из письма. Отключает кнопка: почта сама открывает ссылки для проверки."""
        user_id, sign = r.query.get("u", ""), r.query.get("s", "")
        if not user_id.isdecimal() or not S.same(sign, S.digest(self.s.secret_key, "unsubscribe", user_id)):
            raise web.HTTPNotFound()
        if r.method == "POST":
            self.db.run("UPDATE settings SET email_on=0 WHERE user_id=?", int(user_id))
            content = "<p>Письма с напоминаниями отключены. Включить снова можно в настройках сайта.</p>"
        else:
            content = '<form method="post"><button class="btn" type="submit">Отключить напоминания по почте</button></form>'
        return web.Response(content_type="text/html", text=(
            '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width, initial-scale=1"><title>Мои задачи</title>'
            '<link rel="stylesheet" href="/static/app.css"><main class="app auth"><h1>Мои задачи</h1>'
            f'<div class="card pad">{content}</div></main></html>'))

    # --- защита каждого запроса ---
    @web.middleware
    async def guard(self, r: web.Request, handler: Handler) -> web.StreamResponse:
        try:
            if r.method not in ("GET", "HEAD") and r.path.startswith("/api/"):
                # Чужой сайт не может поставить свой заголовок без разрешения браузера.
                origin = r.headers.get("Origin")
                if r.headers.get("X-App") != "my-tasks":
                    raise Fail(403, "Запрос с другого сайта")
                if origin and origin != self.s.origin:
                    raise Fail(403, "Адрес сайта в настройках сервера другой. Откройте его по адресу "
                                    f"{self.s.origin} или исправьте APP_URL и перезапустите сервер.")
            response = await handler(r)
        except Fail as f:
            response = web.json_response(f.body, status=f.status)
        except web.HTTPRequestEntityTooLarge:
            response = web.json_response({"error": "Слишком большой запрос"}, status=413)
        except web.HTTPException as e:
            self.harden(r, e)
            raise
        except (ConnectionResetError, asyncio.CancelledError):
            raise
        except Exception:
            log.exception("Сбой: %s %s", r.method, r.path)
            response = web.json_response({"error": "Сбой на сервере. Попробуйте ещё раз."}, status=500)
        self.harden(r, response)
        return response

    def harden(self, r: web.Request, response: web.StreamResponse) -> None:
        if response.prepared:
            return
        for key, value in HEADERS.items():
            response.headers.setdefault(key, value)
        if self.s.secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if r.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"


JOBS: web.AppKey[set] = web.AppKey("jobs", set)


async def static_headers(r: web.Request, response: web.StreamResponse) -> None:
    if r.path.startswith("/static/"):
        # Шрифты не меняются; скрипты и стили — сверять, чтобы обновление пришло сразу.
        response.headers["Cache-Control"] = "public, max-age=2592000" if "/fonts/" in r.path else "no-cache"


def make_app(s: Settings, db: DB, *, schedule: bool = True) -> web.Application:
    site = Site(s, db)
    app = web.Application(middlewares=[site.guard], client_max_size=MAX_AUDIO + 1024 * 1024)
    app[JOBS] = set()
    app.add_routes([
        web.get("/", site.index), web.get("/reset", site.link_page), web.get("/verify", site.link_page),
        web.get("/health", site.health),
        web.get("/unsubscribe", site.unsubscribe_mail), web.post("/unsubscribe", site.unsubscribe_mail),
        # Service worker должен лежать в корне: иначе сайт ему не подчиняется.
        web.get("/sw.js", site.root_file), web.get("/manifest.webmanifest", site.root_file),
        web.get("/favicon.ico", site.root_file),
        web.get("/api/auth/options", site.options),
        web.post("/api/auth/register", site.register), web.post("/api/auth/login", site.login),
        web.post("/api/auth/verify", site.verify),
        web.get("/api/auth/google", site.google), web.get("/api/auth/google/callback", site.google_callback),
        web.post("/api/auth/logout", site.logout), web.post("/api/auth/forgot", site.forgot),
        web.post("/api/auth/reset", site.reset), web.post("/api/auth/password", site.change_password),
        web.get("/api/me", site.me), web.delete("/api/me", site.delete_me),
        web.put("/api/settings", site.put_settings),
        web.get("/api/state", site.get_state), web.put("/api/state", site.put_state),
        web.get("/api/export", site.export), web.post("/api/import", site.import_),
        web.post("/api/voice", site.voice),
        web.post("/api/push/subscribe", site.subscribe), web.post("/api/push/unsubscribe", site.unsubscribe_push),
        web.post("/api/push/test", site.test_push),
        web.static("/static", STATIC),
    ])
    app.on_response_prepare.append(static_headers)

    async def background(app: web.Application):
        job = asyncio.create_task(reminders.loop(s, db)) if schedule else None
        yield
        if job:
            job.cancel()
        if app[JOBS]:
            await asyncio.wait(app[JOBS], timeout=10)

    app.cleanup_ctx.append(background)
    return app
