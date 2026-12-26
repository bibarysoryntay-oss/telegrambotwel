"""База: аккаунты, настройки, сессии и один JSON-документ на человека (SQLite)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    email_verified INTEGER NOT NULL DEFAULT 0,
    password_hash TEXT,
    google_id TEXT UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    timezone TEXT NOT NULL,
    morning_time TEXT NOT NULL DEFAULT '09:00',
    evening_time TEXT NOT NULL DEFAULT '21:00',
    push_on INTEGER NOT NULL DEFAULT 1,
    email_on INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,              -- отпечаток токена: сам токен только в cookie
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('verify', 'reset')),
    expires_at INTEGER NOT NULL,
    used_at INTEGER
);
CREATE TABLE IF NOT EXISTS reminders_sent (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('morning', 'evening')),
    PRIMARY KEY (user_id, day, kind)
);
CREATE TABLE IF NOT EXISTS app_state (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    data TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
-- Документ до загрузки из файла: ошиблись файлом — есть откуда вернуть.
CREATE TABLE IF NOT EXISTS state_before_import (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    data TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS push_user ON push_subscriptions(user_id);
"""

MAX_STATE_BYTES = 2_000_000


def empty_state() -> dict[str, Any]:
    return {"tasks": [], "habits": [], "log": {}, "history": {}, "food": {}, "frozenUntil": None}


class Conflict(Exception):
    """Документ уже изменили на другом устройстве."""

    def __init__(self, data: str, version: int):
        self.data, self.version = data, version


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Всё или ничего: ошибка внутри откатывает записанное."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def all(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def run(self, sql: str, *args: Any) -> int:
        """Число изменённых строк."""
        with self.lock:
            return self.conn.execute(sql, args).rowcount

    # --- люди ---
    def create_user(
        self, email: str, name: str, timezone: str, *, password_hash: str | None = None,
        google_id: str | None = None, verified: bool = False, only_first: bool = False,
    ) -> int | None:
        """Id нового человека. only_first — лишь пока в базе никого нет (иначе None)."""
        with self.tx() as c:
            if only_first and c.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                return None
            uid = c.execute(
                "INSERT INTO users(email, email_verified, password_hash, google_id, name, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (email, int(verified), password_hash, google_id, name, int(time.time())),
            ).lastrowid
            c.execute("INSERT INTO settings(user_id, timezone) VALUES (?,?)", (uid, timezone))
            return uid

    def user(self, user_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM users WHERE id=?", user_id)

    def user_by_email(self, email: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM users WHERE email=?", email)

    # --- документ ---
    def get_raw(self, user_id: int) -> tuple[str, int]:
        row = self.one("SELECT data, version FROM app_state WHERE user_id=?", user_id)
        return (row["data"], row["version"]) if row else (json.dumps(empty_state()), 0)

    def get_state(self, user_id: int) -> dict[str, Any]:
        raw, _ = self.get_raw(user_id)
        state = json.loads(raw)
        for key, default in empty_state().items():
            if state.get(key) is None:
                state[key] = default
        return state

    def put_raw(self, user_id: int, data: str, base_version: int) -> int:
        if len(data.encode()) > MAX_STATE_BYTES:
            raise ValueError("данных больше 2 МБ")
        parsed = json.loads(data)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("tasks"), list):
            raise ValueError("неверный формат")
        for t in parsed["tasks"]:
            if not isinstance(t, dict) or not isinstance(t.get("text"), str) or len(t["text"]) > 300:
                raise ValueError("неверная задача")
        with self.tx() as c:
            raw, version = self.get_raw(user_id)
            if version != base_version:
                raise Conflict(raw, version)
            return self._write(c, user_id, data, version)

    @contextmanager
    def edit(self, user_id: int, *, keep_old: bool = False) -> Iterator[dict[str, Any]]:
        """Изменение документа сервером (голос, загрузка из файла)."""
        with self.tx() as c:
            raw, version = self.get_raw(user_id)
            state = self.get_state(user_id)
            yield state
            data = json.dumps(state, ensure_ascii=False)
            if len(data.encode()) > MAX_STATE_BYTES:
                raise ValueError("данных больше 2 МБ")
            if keep_old and version:
                c.execute(
                    "INSERT INTO state_before_import(user_id, data, created_at) VALUES (?,?,?)",
                    (user_id, raw, int(time.time())),
                )
                c.execute(
                    "DELETE FROM state_before_import WHERE user_id=? AND id NOT IN "
                    "(SELECT id FROM state_before_import WHERE user_id=? ORDER BY id DESC LIMIT 5)",
                    (user_id, user_id),
                )
            self._write(c, user_id, data, version)

    @staticmethod
    def _write(c: sqlite3.Connection, user_id: int, data: str, version: int) -> int:
        c.execute(
            "INSERT INTO app_state(user_id, data, version, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET data=excluded.data, version=excluded.version, "
            "updated_at=excluded.updated_at",
            (user_id, data, version + 1, int(time.time())),
        )
        return version + 1

    # --- обслуживание ---
    def cleanup(self) -> None:
        now = int(time.time())
        self.run("DELETE FROM sessions WHERE expires_at < ?", now)
        self.run("DELETE FROM tokens WHERE expires_at < ?", now)
        self.run("DELETE FROM reminders_sent WHERE day < date('now', '-30 days')")

    def backup(self, today: date, keep: int) -> Path | None:
        """Копия базы раз в сутки рядом с ней; старше `keep` дней — удаляются."""
        folder = Path(self.path).parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / f"app-{today.isoformat()}.db"
        if target.exists():
            return None
        # Сначала рядом: оборвётся на середине — битая копия не займёт место целой.
        part = target.with_suffix(".part")
        part.unlink(missing_ok=True)
        source = sqlite3.connect(self.path)
        copy = sqlite3.connect(part)
        try:
            source.backup(copy)
        finally:
            copy.close()
            source.close()
        part.chmod(0o600)
        part.rename(target)
        for old in sorted(folder.glob("app-*.db"))[:-keep]:
            old.unlink()
        return target
