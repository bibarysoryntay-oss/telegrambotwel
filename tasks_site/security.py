"""Пароли, случайные токены, подписи и ограничение частоты запросов."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD = 8
MAX_PASSWORD = 200
EMAIL = re.compile(r"[^@\s<>\"',;:]{1,64}@[^@\s<>\"',;:]{1,180}\.[^@\s<>\"',;:.]{2,60}")

_hasher = PasswordHasher(memory_cost=19_456, time_cost=2, parallelism=1)
# Нет такого email — всё равно считаем хеш: иначе по времени ответа видно, кто есть в базе.
_DUMMY = _hasher.hash(secrets.token_urlsafe(16))
# Один хеш — 19 МБ; пачка входов разом не должна съесть память сервера.
_slots = asyncio.Semaphore(4)


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


def _verify(hashed: str, password: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


async def check_password(hashed: str | None, password: str) -> bool:
    async with _slots:
        ok = await asyncio.to_thread(_verify, hashed or _DUMMY, password)
    return ok and bool(hashed)


def password_problem(password: object) -> str | None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        return f"Пароль — не короче {MIN_PASSWORD} символов"
    if len(password) > MAX_PASSWORD:
        return "Слишком длинный пароль"
    return None


def normal_email(raw: object) -> str | None:
    email = raw.strip().lower() if isinstance(raw, str) else ""
    return email if len(email) <= 254 and EMAIL.fullmatch(email) else None


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(secret: str, purpose: str, value: str) -> str:
    """Отпечаток токена для базы или подпись для ссылки."""
    return hmac.new(secret.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Limiter:
    """Не больше `limit` событий за `window` секунд на ключ. В памяти: процесс один."""

    def __init__(self) -> None:
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def _fresh(self, key: str, window: float) -> deque[float]:
        q = self.hits[key]
        edge = time.monotonic() - window
        while q and q[0] < edge:
            q.popleft()
        return q

    def allow(self, key: str, limit: int, window: float) -> bool:
        if len(self.hits) > 20_000:  # поток выдуманных адресов не должен копиться
            for k in [k for k, q in self.hits.items() if not q or q[-1] < time.monotonic() - 3600]:
                del self.hits[k]
        q = self._fresh(key, window)
        if len(q) >= limit:
            return False
        q.append(time.monotonic())
        return True

    def reset(self, key: str) -> None:
        self.hits.pop(key, None)
