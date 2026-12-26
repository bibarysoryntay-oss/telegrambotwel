"""Настройки из переменных окружения.

SECRET_KEY и ключи VAPID можно не задавать: при первом запуске они создаются
сами и лежат рядом с базой, на постоянном диске (файлы 0600). Заданы в
окружении — берутся оттуда.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool) -> bool:
    raw = env(name).lower()
    return default if not raw else raw in ("1", "true", "yes", "on", "да")


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def _secret_key(data_dir: Path) -> str:
    if env("SECRET_KEY"):
        return env("SECRET_KEY")
    path = data_dir / "secret.key"
    if not path.exists():
        _write_private(path, secrets.token_urlsafe(48))
    return path.read_text().strip()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _vapid(data_dir: Path) -> tuple[str, str]:
    """(открытый, закрытый) ключи Web Push в base64url."""
    if env("VAPID_PUBLIC_KEY") and env("VAPID_PRIVATE_KEY"):
        return env("VAPID_PUBLIC_KEY"), env("VAPID_PRIVATE_KEY")
    path = data_dir / "vapid.json"
    if not path.exists():
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        public = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        private = key.private_numbers().private_value.to_bytes(32, "big")
        _write_private(path, json.dumps({"public": _b64(public), "private": _b64(private)}))
    keys = json.loads(path.read_text())
    return keys["public"], keys["private"]


@dataclass(frozen=True)
class Settings:
    app_url: str
    secret_key: str
    db_path: Path
    port: int
    allow_signup: bool
    trust_proxy: bool
    timezone: str
    google_id: str
    google_secret: str
    vapid_public: str
    vapid_private: str
    mail_from: str
    smtp_url: str
    resend_key: str
    brevo_key: str
    backup_keep: int = 14

    @property
    def origin(self) -> str:
        u = urlsplit(self.app_url)
        return f"{u.scheme}://{u.netloc}"

    @property
    def secure(self) -> bool:
        return self.app_url.startswith("https://")

    @property
    def cookie(self) -> str:
        # __Host-: браузер примет cookie только по HTTPS и только от этого адреса.
        return "__Host-sid" if self.secure else "sid"

    @property
    def google(self) -> bool:
        return bool(self.google_id and self.google_secret)

    @property
    def mail(self) -> bool:
        return bool(self.mail_from and (self.smtp_url or self.resend_key or self.brevo_key))


def load() -> Settings:
    if env("DATABASE_URL"):
        raise SystemExit("PostgreSQL не поддерживается: уберите DATABASE_URL и задайте DATABASE_PATH (файл SQLite)")
    volume = env("RAILWAY_VOLUME_MOUNT_PATH")
    if env("RAILWAY_ENVIRONMENT") and not volume:
        # Без диска всё работало бы до первого обновления, а потом данные исчезли бы.
        raise SystemExit("Подключите диск: в Railway добавьте Volume к этому сервису, путь /data")
    default_db = f"{volume or 'data'}/app.db"
    db_path = Path(env("DATABASE_PATH", default_db))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    port = int(env("PORT", "8080"))
    domain = env("RAILWAY_PUBLIC_DOMAIN")
    app_url = (env("APP_URL") or (f"https://{domain}" if domain else f"http://localhost:{port}")).rstrip("/")
    tz = env("DEFAULT_TIMEZONE", "Asia/Almaty")
    ZoneInfo(tz)  # опечатка в поясе — ошибка при запуске, а не в девять утра
    public, private = _vapid(db_path.parent)
    return Settings(
        app_url=app_url,
        secret_key=_secret_key(db_path.parent),
        db_path=db_path,
        port=port,
        allow_signup=_flag("ALLOW_SIGNUP", False),
        # За прокси хостинга (Railway) адрес посетителя приходит в заголовке.
        trust_proxy=_flag("TRUST_PROXY", bool(domain or env("RAILWAY_ENVIRONMENT"))),
        timezone=tz,
        google_id=env("GOOGLE_CLIENT_ID"),
        google_secret=env("GOOGLE_CLIENT_SECRET"),
        vapid_public=public,
        vapid_private=private,
        mail_from=env("MAIL_FROM"),
        smtp_url=env("SMTP_URL"),
        resend_key=env("RESEND_API_KEY"),
        brevo_key=env("BREVO_API_KEY"),
    )
