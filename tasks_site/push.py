"""Web Push: уведомления в браузер на все подписанные устройства."""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import urlsplit

import requests
from pywebpush import WebPushException, webpush

from .config import Settings
from .db import DB

log = logging.getLogger(__name__)

# Адрес подписки присылает браузер, а стучится по нему наш сервер. Поэтому —
# только известные службы: иначе сайт заставили бы ходить по внутренней сети.
PUSH_HOSTS = ("fcm.googleapis.com", "push.apple.com", "push.services.mozilla.com", "notify.windows.com")


def allowed_endpoint(url: object) -> bool:
    if not isinstance(url, str) or len(url) > 1000:
        return False
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port
    except ValueError:
        return False
    return (
        u.scheme == "https" and port in (None, 443) and u.username is None
        and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS)
    )


def _send(s: Settings, sub: dict, payload: str) -> int:
    contact = s.mail_from.rsplit("<", 1)[-1].rstrip(">") if s.mail_from else ""
    try:
        r = webpush(
            {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=payload, vapid_private_key=s.vapid_private,
            vapid_claims={"sub": f"mailto:{contact}" if contact else s.app_url},
            ttl=3 * 3600, timeout=15,
        )
        return r.status_code
    except WebPushException as e:
        return e.response.status_code if e.response is not None else 0
    except (requests.RequestException, ValueError):
        return 0


async def notify(s: Settings, db: DB, user_id: int, title: str, body: str, tag: str) -> int:
    """Скольким устройствам ушло. Подписки, которых больше нет, удаляются."""
    payload = json.dumps({"title": title, "body": body, "tag": tag, "url": "/"}, ensure_ascii=False)
    subs = [dict(r) for r in db.all("SELECT * FROM push_subscriptions WHERE user_id=?", user_id)]
    codes = await asyncio.gather(*(asyncio.to_thread(_send, s, sub, payload) for sub in subs))
    for sub, code in zip(subs, codes):
        if code in (404, 410):
            db.run("DELETE FROM push_subscriptions WHERE id=?", sub["id"])
        elif not 200 <= code < 300:
            log.warning("Push не ушёл: ответ %s", code)
    return sum(200 <= c < 300 for c in codes)
