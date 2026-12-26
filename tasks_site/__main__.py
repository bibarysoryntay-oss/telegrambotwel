"""Запуск: `python -m tasks_site`. Ещё: `python -m tasks_site password EMAIL` — новый пароль из консоли."""

from __future__ import annotations

import asyncio
import getpass
import logging
import os
import sys
from pathlib import Path

from aiohttp import web

from .config import load

RUN_AS = 10001


def drop_root() -> None:
    """Диск хостинга принадлежит root: отдаём папку себе и дальше работаем без его прав."""
    volume = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or "/data")
    if os.getuid() != 0 or not volume.is_dir():
        return
    for path in [volume, *volume.rglob("*")]:
        os.chown(path, RUN_AS, RUN_AS, follow_symlinks=False)
    os.setgroups([])
    os.setgid(RUN_AS)
    os.setuid(RUN_AS)


def set_password(email: str) -> None:
    from .db import DB
    from .security import hash_password, password_problem

    db = DB(load().db_path)
    user = db.user_by_email(email.strip().lower())
    if not user:
        raise SystemExit("Такого email нет")
    password = getpass.getpass("Новый пароль: ")
    problem = password_problem(password)
    if problem:
        raise SystemExit(problem)
    # Из консоли сервера — точно хозяин: заодно подтверждаем email, иначе без писем не войти.
    db.run("UPDATE users SET password_hash=?, email_verified=1 WHERE id=?",
           asyncio.run(hash_password(password)), user["id"])
    db.run("DELETE FROM sessions WHERE user_id=?", user["id"])
    print("Готово. Все устройства вышли из аккаунта.")


def main() -> None:
    os.umask(0o077)
    drop_root()
    if sys.argv[1:2] == ["password"] and len(sys.argv) == 3:
        return set_password(sys.argv[2])
    from .db import DB
    from .web import make_app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Адреса запросов к внешним службам в лог не пишем.
    for name in ("httpx", "httpcore", "anthropic", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
    s = load()
    logging.info(
        "Сайт: %s · Google: %s · письма: %s · регистрация: %s", s.app_url,
        "да" if s.google else "нет", "да" if s.mail else "нет", "открыта" if s.allow_signup else "только первый",
    )
    db = DB(s.db_path)
    # Журнал запросов выключен: в адресах бывают подписи и коды входа.
    web.run_app(make_app(s, db), host="0.0.0.0", port=s.port, access_log=None, print=None)
    db.close()


if __name__ == "__main__":
    main()
