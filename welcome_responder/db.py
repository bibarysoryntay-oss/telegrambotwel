"""SQLite: история переписки, режим диалога (бот/менеджер), защита от повторов."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS threads (
    user_id TEXT PRIMARY KEY,
    username TEXT DEFAULT '',
    human_until TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    channel TEXT NOT NULL,          -- dm | comment
    author TEXT NOT NULL,           -- client | bot | manager
    text TEXT,
    at TEXT
);
CREATE INDEX IF NOT EXISTS messages_user ON messages(user_id, id);
CREATE TABLE IF NOT EXISTS rule_sends (user_id TEXT, rule TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS links (     -- на что отвечает менеджер из Telegram
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT,                      -- dm | comment
    target_id TEXT,                 -- IGSID или id комментария
    user_id TEXT,
    username TEXT,
    at TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # --- повторы вебхуков и наши собственные сообщения ---
    def mark_seen(self, key: str) -> bool:
        """True, если ключ новый (событие ещё не обрабатывали)."""
        with self.conn() as c:
            return c.execute("INSERT OR IGNORE INTO seen(key, at) VALUES (?,?)", (key, iso(now()))).rowcount > 0

    def is_seen(self, key: str) -> bool:
        with self.conn() as c:
            return c.execute("SELECT 1 FROM seen WHERE key=?", (key,)).fetchone() is not None

    # --- диалоги ---
    def set_username(self, user_id: str, username: str) -> None:
        if not username:
            return
        with self.conn() as c:
            c.execute("INSERT INTO threads(user_id, username) VALUES (?,?) "
                      "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username", (user_id, username))

    def username(self, user_id: str) -> str:
        with self.conn() as c:
            r = c.execute("SELECT username FROM threads WHERE user_id=?", (user_id,)).fetchone()
            return r["username"] if r and r["username"] else ""

    def set_human(self, user_id: str, hours: float | None) -> None:
        """hours=None — вернуть диалог боту."""
        until = iso(now() + timedelta(hours=hours)) if hours else None
        with self.conn() as c:
            c.execute("INSERT INTO threads(user_id, human_until) VALUES (?,?) "
                      "ON CONFLICT(user_id) DO UPDATE SET human_until=excluded.human_until", (user_id, until))

    def is_human(self, user_id: str) -> bool:
        with self.conn() as c:
            r = c.execute("SELECT human_until FROM threads WHERE user_id=?", (user_id,)).fetchone()
        return bool(r and r["human_until"] and datetime.fromisoformat(r["human_until"]) > now())

    def add_message(self, user_id: str, channel: str, author: str, text: str) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO messages(user_id, channel, author, text, at) VALUES (?,?,?,?,?)",
                      (user_id, channel, author, text, iso(now())))

    def history(self, user_id: str, limit: int = 20) -> list[sqlite3.Row]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM messages WHERE user_id=? ORDER BY id DESC LIMIT ?",
                             (user_id, limit)).fetchall()
        return list(reversed(rows))

    # --- правила: не слать одному человеку одно и то же слишком часто ---
    def rule_sent_recently(self, user_id: str, rule: str, hours: float) -> bool:
        since = iso(now() - timedelta(hours=hours))
        with self.conn() as c:
            return c.execute("SELECT 1 FROM rule_sends WHERE user_id=? AND rule=? AND at>?",
                             (user_id, rule, since)).fetchone() is not None

    def last_rule(self, user_id: str) -> str:
        with self.conn() as c:
            r = c.execute("SELECT rule FROM rule_sends WHERE user_id=? ORDER BY rowid DESC LIMIT 1", (user_id,)).fetchone()
        return r["rule"] if r else ""

    def mark_rule_sent(self, user_id: str, rule: str) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO rule_sends(user_id, rule, at) VALUES (?,?,?)", (user_id, rule, iso(now())))

    # --- ссылки для кнопок в Telegram ---
    def add_link(self, kind: str, target_id: str, user_id: str, username: str) -> int:
        with self.conn() as c:
            return c.execute("INSERT INTO links(kind, target_id, user_id, username, at) VALUES (?,?,?,?,?)",
                             (kind, target_id, user_id, username, iso(now()))).lastrowid

    def link(self, link_id: int) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("SELECT * FROM links WHERE id=?", (link_id,)).fetchone()

    def recent_outgoing(self, user_id: str, hours: float = 24) -> list[str]:
        since = iso(now() - timedelta(hours=hours))
        with self.conn() as c:
            rows = c.execute("SELECT text FROM messages WHERE user_id=? AND author IN ('bot','manager') AND at>?",
                             (user_id, since)).fetchall()
        return [r["text"] for r in rows]

    # --- произвольные значения (состояние опроса) ---
    def get_value(self, key: str) -> str | None:
        with self.conn() as c:
            r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def set_value(self, key: str, value: str) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, value))

    # --- общий выключатель ---
    def get_flag(self, key: str, default: bool = True) -> bool:
        with self.conn() as c:
            r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return default if r is None else r["value"] == "1"

    def set_flag(self, key: str, value: bool) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO kv(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                      (key, "1" if value else "0"))
