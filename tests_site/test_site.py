"""Сервер «Моих задач». Запуск: python -m pytest tests_site"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tasks_site import mail, push, reminders, transfer
from tasks_site import tasks as T
from tasks_site import voice as V
from tasks_site import web as W
from tasks_site.config import Settings
from tasks_site.db import DB, empty_state

APP = {"X-App": "my-tasks"}
PASSWORD = "synthetic-pass-1"


def settings(tmp_path, **changes) -> Settings:
    base = dict(
        app_url="http://127.0.0.1", secret_key="test", db_path=tmp_path / "app.db", port=0, allow_signup=True,
        trust_proxy=False, timezone="Asia/Almaty", google_id="", google_secret="", vapid_public="", vapid_private="",
        mail_from="", smtp_url="", resend_key="", brevo_key="",
    )
    return Settings(**{**base, **changes})


class Env:
    def __init__(self, s: Settings):
        self.s, self.db, self.letters, self.clients = s, DB(s.db_path), [], []

    async def client(self) -> TestClient:
        app = W.make_app(self.s, self.db, schedule=False)
        c = TestClient(TestServer(app), headers=APP)
        await c.start_server()
        self.clients.append(c)
        return c


@pytest.fixture
async def make(tmp_path, monkeypatch):
    made = []

    def build(**changes) -> Env:
        env = Env(settings(tmp_path, **changes))

        async def fake_send(s, to, subject, content, unsubscribe=None):
            env.letters.append((to, subject, str(content), unsubscribe))

        monkeypatch.setattr(mail, "send", fake_send)
        made.append(env)
        return env

    yield build
    for env in made:
        for c in env.clients:
            await c.close()
        env.db.close()


async def register(c: TestClient, email="a@example.com", **extra):
    return await c.post("/api/auth/register", json={"email": email, "password": PASSWORD, **extra})


async def settle(c: TestClient) -> None:
    """Дождаться писем: они уходят после ответа."""
    import asyncio

    while c.server.app[W.JOBS]:
        await asyncio.wait(c.server.app[W.JOBS])


WITH_MAIL = dict(mail_from="me@example.com", resend_key="x")


# ---------- вход ----------
async def test_nothing_without_login(make):
    c = await make().client()
    for method, path in [("GET", "state"), ("GET", "me"), ("GET", "export"), ("PUT", "state"), ("PUT", "settings"),
                         ("POST", "import"), ("POST", "voice"), ("POST", "push/subscribe"), ("POST", "push/test"),
                         ("POST", "push/unsubscribe"), ("POST", "auth/password"), ("DELETE", "me")]:
        r = await c.request(method, f"/api/{path}", json={})
        assert r.status == 401, path
    assert 'id="form"' in await (await c.get("/")).text()


async def test_register_login_logout(make):
    env = make()
    c = await env.client()
    r = await register(c, "  A@Example.com ", name="Айгуль", timezone="Asia/Tashkent")
    assert r.status == 201 and (await r.json())["verify"] is False
    cookie = r.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Max-Age=2592000" in cookie
    me = await (await c.get("/api/me")).json()
    assert (me["email"], me["name"], me["timezone"]) == ("a@example.com", "Айгуль", "Asia/Tashkent")
    state = json.loads((await (await c.get("/api/state")).json())["data"])
    assert state == empty_state()  # новый человек начинает с пустых списков
    assert 'id="add"' in await (await c.get("/")).text()

    await c.post("/api/auth/logout", json={})
    assert (await c.get("/api/state")).status == 401
    assert (await c.post("/api/auth/login", json={"email": "a@example.com", "password": "wrong-one-1"})).status == 401
    assert (await c.post("/api/auth/login", json={"email": "A@example.com", "password": PASSWORD})).status == 200
    assert (await c.get("/api/state")).status == 200
    # В базе нет ни пароля, ни токена сессии.
    dump = "\n".join(env.db.conn.iterdump())
    assert PASSWORD not in dump and "$argon2id$" in dump


async def test_secure_cookie_on_https(make):
    env = make(app_url="https://tasks.example.com")
    r = await register(await env.client())
    assert r.headers["Set-Cookie"].startswith("__Host-sid=") and "Secure" in r.headers["Set-Cookie"]
    assert "Strict-Transport-Security" in r.headers


async def test_only_first_account_when_signup_closed(make):
    env = make(allow_signup=False)
    c = await env.client()
    assert (await (await c.get("/api/auth/options")).json())["signup"] is True
    assert (await register(c)).status == 201
    assert (await (await c.get("/api/auth/options")).json())["signup"] is False
    assert (await register(c, "b@example.com")).status == 403


async def test_register_twice_without_mail_does_not_take_over(make):
    env = make()
    await register(await env.client())
    other = await env.client()
    assert (await other.post("/api/auth/register", json={"email": "a@example.com", "password": "another-pass"})).status == 409
    assert (await other.get("/api/me")).status == 401


async def test_ten_attempts_per_quarter(make):
    env = make()
    c = await env.client()
    await register(c)
    await c.post("/api/auth/logout", json={})
    codes = [(await c.post("/api/auth/login", json={"email": "a@example.com", "password": "bad-pass-1"})).status
             for _ in range(11)]
    assert codes == [401] * 10 + [429]
    assert (await c.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})).status == 429


async def test_forged_forwarded_header(make):
    """Посетитель дописывает адреса слева; считаем только тот, что поставил прокси."""
    env = make(trust_proxy=True)
    c = await env.client()
    codes = [(await c.post("/api/auth/login", json={"email": "x@example.com", "password": "bad-pass-1"},
                           headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.7"})).status for i in range(11)]
    assert codes[-1] == 429


async def test_mail_confirmation(make):
    env = make(**WITH_MAIL)
    c = await env.client()
    assert (await (await register(c)).json())["verify"] is True
    await settle(c)
    assert (await c.get("/api/me")).status == 401
    assert (await c.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})).status == 403
    await settle(c)
    token = env.letters[-1][2].split("/verify#")[1].split('"')[0].split("'")[0].split("\\")[0].split()[0]
    assert (await c.post("/api/auth/verify", json={"token": "нет"})).status == 400
    assert (await c.post("/api/auth/verify", json={"token": token})).status == 200
    assert (await c.post("/api/auth/verify", json={"token": token})).status == 400
    assert (await c.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})).status == 200


def link_token(env: Env, kind: str) -> str:
    import re

    return re.search(rf"/{kind}#([\w-]+)", env.letters[-1][2]).group(1)


async def test_reset_password_once_and_logs_out_everywhere(make):
    env = make(**WITH_MAIL)
    c = await env.client()
    uid = env.db.create_user("a@example.com", "", "Asia/Almaty", password_hash=None, verified=True)
    r = await c.post("/api/auth/forgot", json={"email": "nobody@example.com"})
    assert r.status == 200 and not env.letters
    assert (await c.post("/api/auth/forgot", json={"email": "a@example.com"})).status == 200
    await settle(c)
    token = link_token(env, "reset")
    env.db.run("INSERT INTO sessions VALUES ('old', ?, ?)", uid, int(time.time()) + 999)
    body = {"token": token, "password": "brand-new-pass"}
    assert (await c.post("/api/auth/reset", json={**body, "password": "short"})).status == 400
    assert (await c.post("/api/auth/reset", json=body)).status == 200
    assert not env.db.one("SELECT 1 FROM sessions WHERE id='old'")
    assert (await c.post("/api/auth/reset", json=body)).status == 400
    # Просроченная ссылка.
    await c.post("/api/auth/forgot", json={"email": "a@example.com"})
    await settle(c)
    env.db.run("UPDATE tokens SET expires_at=?", int(time.time()) - 1)
    assert (await c.post("/api/auth/reset", json={**body, "token": link_token(env, "reset")})).status == 400


async def test_other_site_is_refused(make):
    c = await make().client()
    await register(c)
    body = {"data": json.dumps(empty_state()), "version": 0}
    assert (await c.put("/api/state", json=body, headers={"X-App": ""})).status == 403
    assert (await c.put("/api/state", json=body, headers={"Origin": "https://evil.example"})).status == 403


async def test_change_password_and_delete(make):
    env = make()
    c, other = await env.client(), await env.client()
    await register(c)
    await other.post("/api/auth/login", json={"email": "a@example.com", "password": PASSWORD})
    assert (await c.post("/api/auth/password", json={"current": "nope", "password": "next-pass-1"})).status == 403
    assert (await c.post("/api/auth/password", json={"current": PASSWORD, "password": "next-pass-1"})).status == 200
    assert (await c.get("/api/me")).status == 200 and (await other.get("/api/me")).status == 401
    assert (await c.delete("/api/me", json={"current": PASSWORD})).status == 403
    assert (await c.delete("/api/me", json={"current": "next-pass-1"})).status == 200
    for table in ("users", "settings", "sessions", "app_state"):
        assert not env.db.all(f"SELECT * FROM {table}"), table


# ---------- Google ----------
async def google(env: Env, c: TestClient, monkeypatch, claims: dict, state: str | None = None):
    async def profile(self, code, verifier):
        return claims

    monkeypatch.setattr(W.Site, "google_profile", profile)
    r = await c.get("/api/auth/google?tz=Asia/Tashkent", allow_redirects=False)
    from urllib.parse import parse_qs, urlsplit

    real = parse_qs(urlsplit(r.headers["Location"]).query)["state"][0]
    return await c.get(f"/api/auth/google/callback?code=1&state={state or real}", allow_redirects=False)


GOOGLE = dict(google_id="g", google_secret="s")
CLAIMS = {"email": "a@example.com", "sub": "42", "email_verified": True, "name": "А"}


async def test_google_new_and_same_email(make, monkeypatch):
    env = make(**GOOGLE)
    c = await env.client()
    r = await google(env, c, monkeypatch, CLAIMS)
    assert r.status == 302 and r.headers["Location"] == "/"
    me = await (await c.get("/api/me")).json()
    assert me["timezone"] == "Asia/Tashkent" and me["hasPassword"] is False
    again = await env.client()
    await google(env, again, monkeypatch, CLAIMS)
    assert env.db.one("SELECT count(*) n FROM users")["n"] == 1
    assert (await c.delete("/api/me", json={"current": "b@example.com"})).status == 403
    assert (await c.delete("/api/me", json={"current": "a@example.com"})).status == 200


async def test_google_joins_password_account(make, monkeypatch):
    env = make(**GOOGLE)
    await register(await env.client())
    c = await env.client()
    await google(env, c, monkeypatch, CLAIMS)
    me = await (await c.get("/api/me")).json()
    assert me["hasPassword"] is True and env.db.one("SELECT count(*) n FROM users")["n"] == 1


@pytest.mark.parametrize("claims, state", [
    (CLAIMS, "forged"), ({**CLAIMS, "email_verified": False}, None), ({**CLAIMS, "sub": ""}, None)])
async def test_google_refused(make, monkeypatch, claims, state):
    env = make(**GOOGLE)
    c = await env.client()
    r = await google(env, c, monkeypatch, claims, state)
    assert r.headers["Location"] == "/?problem=google" and not env.db.all("SELECT * FROM users")


async def test_google_closed_signup(make, monkeypatch):
    env = make(**GOOGLE, allow_signup=False)
    await register(await env.client(), "owner@example.com")
    r = await google(env, await env.client(), monkeypatch, CLAIMS)
    assert r.headers["Location"] == "/?problem=closed"


# ---------- данные ----------
async def test_state_versions(make):
    env = make()
    c = await env.client()
    await register(c)
    start = (await (await c.get("/api/state")).json())["version"]
    doc = {**empty_state(), "tasks": [{"id": "1", "text": "x", "date": None, "done": False}]}
    r = await c.put("/api/state", json={"data": json.dumps(doc), "version": start})
    assert (await r.json())["version"] == start + 1
    r = await c.put("/api/state", json={"data": json.dumps(empty_state()), "version": start})
    late = await r.json()
    assert r.status == 409 and json.loads(late["data"]) == doc and late["version"] == start + 1
    for bad in ("не json", "[]", "{}", json.dumps({**doc, "x": "я" * 2_000_000})):
        assert (await c.put("/api/state", json={"data": bad, "version": start + 1})).status in (400, 413)


async def test_people_do_not_see_each_other(make):
    env = make()
    a, b = await env.client(), await env.client()
    await register(a)
    await register(b, "b@example.com")
    v = (await (await a.get("/api/state")).json())["version"]
    doc = {**empty_state(), "tasks": [{"id": "1", "text": "секрет", "date": None, "done": False}]}
    await a.put("/api/state", json={"data": json.dumps(doc), "version": v})
    assert "секрет" not in await (await b.get("/api/state")).text()
    assert "секрет" not in await (await b.get("/api/export")).text()


async def test_export_import_round_trip(make):
    env = make()
    c = await env.client()
    await register(c)
    doc = {
        "tasks": [
            {"id": "t1", "text": "Аренда", "date": "2026-01-31", "done": True, "doneDay": "2026-02-01", "created": 5,
             "repeat": "monthly", "repeatDay": 31, "nextId": "t2"},
            {"id": "t2", "text": "Аренда", "date": "2026-02-28", "done": False, "doneDay": None, "created": 6,
             "repeat": "monthly", "repeatDay": 31},
        ],
        "habits": [
            {"id": "h1", "name": "Чтение", "kind": "daily", "start": "2026-01-01", "stopped": None, "color": "#e5264f"},
            {"id": "h2", "name": "Спорт", "kind": "weekly", "start": "2026-01-01", "stopped": None, "color": "#2f8f5b",
             "goal": 5, "options": [{"key": "train", "label": "Тренировка", "icon": "🏋️"}]},
        ],
        "log": {"2026-01-02": {"h1": True, "h2": ["train"]}},
        "history": {"2026-01-02": {"done": 1, "total": 2}},
        "food": {"2026-01-02": {"breakfast": "good", "with": {"lunch": {"sweet": "over"}}, "notes": {"lunch": "плов"}}},
        "frozenUntil": "2026-01-02",
    }
    r = await c.post("/api/import", json={"file": doc, "mode": "replace"})
    assert r.status == 200 and (await r.json())["tasks"] == 2
    exported = await (await c.get("/api/export")).json()
    assert exported["data"] == doc  # выгрузка возвращает ровно то, что загрузили
    # Повторная загрузка того же файла ничего не удваивает.
    await c.post("/api/import", json={"file": exported, "mode": "merge"})
    assert (await (await c.get("/api/export")).json())["data"] == doc
    assert (await c.post("/api/import", json={"file": {"x": 1}, "mode": "replace"})).status == 400
    assert (await (await c.get("/api/export")).json())["data"] == doc


def test_import_keeps_only_known_fields():
    state = transfer.clean({"tasks": [
        {"id": "<img>", "text": "a" * 999, "date": "2026-02-31", "done": "yes", "evil": 1}, "мусор", {"text": " "}],
        "habits": [{"id": "h", "name": "x", "color": "red;}"}], "log": {"h": 1}, "food": {"2026-01-01": {"lunch": 5}}})
    (task,) = state["tasks"]
    assert task["id"] != "<img>" and len(task["text"]) == 300 and task["date"] is None and task["done"] is False
    assert "evil" not in task and "color" not in state["habits"][0] and not state["food"] and not state["log"]


# ---------- настройки и уведомления ----------
async def test_settings(make):
    c = await make().client()
    await register(c)
    assert (await c.put("/api/settings", json={"timezone": "Asia/Tashkent", "morning": "08:15", "name": "Б"})).status == 200
    me = await (await c.get("/api/me")).json()
    assert (me["timezone"], me["morning"], me["name"]) == ("Asia/Tashkent", "08:15", "Б")
    for bad in ({"timezone": "Mars/Base"}, {"morning": "25:00"}, {"evening": 9}, {"mail": True}):
        assert (await c.put("/api/settings", json=bad)).status == 400, bad


@pytest.mark.parametrize("url, good", [
    ("https://fcm.googleapis.com/fcm/send/x", True), ("https://web.push.apple.com/x", True),
    ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
    ("http://fcm.googleapis.com/x", False), ("https://127.0.0.1/x", False), ("https://evilfcm.googleapis.com.ru/x", False),
    ("https://fcm.googleapis.com@10.0.0.1/x", False), ("https://fcm.googleapis.com:8443/x", False), (None, False)])
def test_push_only_to_known_services(url, good):
    assert push.allowed_endpoint(url) is good


async def test_push_subscription_moves_to_last_user(make):
    env = make()
    a, b = await env.client(), await env.client()
    await register(a)
    await register(b, "b@example.com")
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    assert (await a.post("/api/push/subscribe", json=sub)).status == 200
    assert (await b.post("/api/push/subscribe", json=sub)).status == 200
    assert (await (await a.get("/api/me")).json())["devices"] == 0
    await b.post("/api/auth/logout", json={"endpoint": sub["endpoint"]})
    assert not env.db.all("SELECT * FROM push_subscriptions")


@pytest.fixture
def reminded(make, monkeypatch):
    env = make(**WITH_MAIL)
    pushes = []

    async def notify(s, db, user_id, title, body, tag):
        pushes.append((user_id, title, body))
        return 1

    monkeypatch.setattr(push, "notify", notify)

    def person(email, tz, **state):
        uid = env.db.create_user(email, "", tz, password_hash="x", verified=True)
        env.db.run("INSERT INTO push_subscriptions(user_id, endpoint, p256dh, auth, created_at) VALUES (?,?,?,?,0)",
                   uid, email, "k", "a")
        with env.db.edit(uid) as doc:
            doc.update(state)
        return uid

    env.pushes, env.person = pushes, person
    return env


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


async def test_reminders_by_own_clock_and_once(reminded):
    env = reminded
    almaty = env.person("a@example.com", "Asia/Almaty", tasks=[
        {"id": "1", "text": "Позвонить", "date": "2026-01-09", "done": False, "created": 1}])
    london = env.person("b@example.com", "Europe/London")
    assert await reminders.tick(env.s, env.db, at("2026-01-10T03:59")) == 0
    assert await reminders.tick(env.s, env.db, at("2026-01-10T04:00")) == 1  # 09:00 в Алматы
    assert await reminders.tick(env.s, env.db, at("2026-01-10T04:01")) == 0  # дважды — никогда
    assert env.pushes == [(almaty, "Доброе утро!", "На сегодня 1 дело, 1 перенесено\n• Позвонить")]
    assert await reminders.tick(env.s, env.db, at("2026-01-10T09:00")) == 1
    assert env.pushes[-1][0] == london
    # Сервер лежал с утра до вечера: утреннее уже не нужно, вечернее придёт.
    await reminders.tick(env.s, env.db, at("2026-01-11T16:30"))
    assert env.pushes[-1][1] == "Итоги дня" and env.pushes[-1][0] == almaty


async def test_evening_is_silent_without_plans(reminded):
    env = reminded
    env.person("a@example.com", "Asia/Almaty")
    assert await reminders.tick(env.s, env.db, at("2026-01-10T16:00")) == 0 and not env.pushes


async def test_mail_reminder_and_unsubscribe(reminded):
    env = reminded
    uid = env.person("a@example.com", "Asia/Almaty")
    env.db.run("UPDATE settings SET email_on=1, push_on=0")
    await reminders.tick(env.s, env.db, at("2026-01-10T04:00"))
    assert not env.pushes and env.letters[-1][0] == "a@example.com"
    url = env.letters[-1][3].removeprefix(env.s.app_url)
    c = await env.client()
    assert (await c.get(url + "0")).status == 404
    assert (await c.get(url)).status == 200  # почта сама открывает ссылки — это не отписка
    assert env.db.one("SELECT email_on FROM settings WHERE user_id=?", uid)["email_on"] == 1
    assert (await c.post(url, headers={"X-App": ""})).status == 200
    assert env.db.one("SELECT email_on FROM settings WHERE user_id=?", uid)["email_on"] == 0


# ---------- голос ----------
async def test_voice(make, monkeypatch):
    env = make()
    c = await env.client()
    await register(c)
    for key in ("GROQ_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert (await c.post("/api/voice", data=b"123")).status == 503
    monkeypatch.setenv("GROQ_API_KEY", "synthetic")

    async def transcribe(audio, name, cfg, mime):
        return "Купить хлеб; позвонить маме"

    monkeypatch.setattr(V, "transcribe", transcribe)
    r = await (await c.post("/api/voice", data=b"123", headers={"Content-Type": "audio/webm"})).json()
    assert r["added"] == 2 and len(r["ids"]) == 2
    tasks = json.loads(r["data"])["tasks"]
    assert {t["id"] for t in tasks} == set(r["ids"])


# ---------- обслуживание ----------
def test_backup(tmp_path):
    db = DB(tmp_path / "app.db")
    db.create_user("a@example.com", "", "Asia/Almaty")
    day = date(2026, 1, 1)
    assert db.backup(day, 2) and db.backup(day, 2) is None
    for i in (1, 2):
        db.backup(day + timedelta(days=i), 2)
    files = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert files == ["app-2026-01-02.db", "app-2026-01-03.db"]
    copy = DB(tmp_path / "backups" / files[-1])
    assert copy.user_by_email("a@example.com")
    copy.close()
    db.close()


async def test_pages_and_headers(make):
    c = await make().client()
    for path in ("/", "/reset", "/verify", "/sw.js", "/manifest.webmanifest", "/health", "/favicon.ico",
                 "/static/app.css", "/static/fonts/onest-cyrillic-wght-normal.woff2"):
        r = await c.get(path)
        assert r.status == 200, path
        assert "script-src 'self'" in r.headers["Content-Security-Policy"], path
    for path in ("/static/../config.py", "/static/%2e%2e/config.py", "/data/app.db", "/api/auth/google"):
        assert (await c.get(path)).status == 404, path


def test_push_is_encrypted_and_signed(tmp_path, monkeypatch):
    """Ключи, которые сайт создаёт сам, подходят для настоящей отправки."""
    import base64
    from urllib.parse import urlsplit

    import requests
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from tasks_site import config

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    calls = []

    def post(url, **kw):
        calls.append((urlsplit(url).hostname, kw["headers"], kw["data"]))
        r = requests.Response()
        r.status_code = 201
        return r

    monkeypatch.setattr(requests, "post", post)
    public, private = config._vapid(tmp_path)
    assert config._vapid(tmp_path) == (public, private)  # после перезапуска — те же
    device = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/x", "p256dh": b64(device), "auth": b64(b"0" * 16)}
    s = settings(tmp_path, vapid_public=public, vapid_private=private, app_url="https://tasks.example.com")
    assert push._send(s, sub, "секретный текст") == 201
    ((host, headers, body),) = calls
    assert host == "fcm.googleapis.com" and "секретный".encode() not in body
    assert public in str(headers)


def test_railway_needs_volume(tmp_path, monkeypatch):
    from tasks_site import config

    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.delenv("RAILWAY_VOLUME_MOUNT_PATH", raising=False)
    for name in ("DATABASE_PATH", "APP_URL", "TRUST_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        config.load()
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path))
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "x.up.railway.app")
    s = config.load()
    assert s.db_path == tmp_path / "app.db" and s.app_url == "https://x.up.railway.app" and s.trust_proxy
    for name in ("secret.key", "vapid.json"):
        assert (tmp_path / name).stat().st_mode & 0o077 == 0
