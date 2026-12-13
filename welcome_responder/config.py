"""Настройки автоответчика (.env) и файлы replies.yaml / faq.md."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from welcome_scout.config import ROOT, _env, load_business_profile  # noqa: F401  (.env загружается при импорте)


def _ids(raw: str) -> tuple[int, ...]:
    return tuple(int(x) for x in raw.replace(" ", "").split(",") if x)


@dataclass(frozen=True)
class ResponderSettings:
    # Telegram: отдельный бот для менеджеров (если пусто — тот же, что у разведки; тогда не запускайте их одновременно)
    telegram_token: str = field(default_factory=lambda: _env("RESPONDER_BOT_TOKEN") or _env("TELEGRAM_BOT_TOKEN"))
    manager_chat_ids: tuple[int, ...] = field(
        default_factory=lambda: _ids(_env("RESPONDER_CHAT_IDS") or _env("TELEGRAM_ALLOWED_CHAT_IDS"))
    )

    # Instagram / Meta
    ig_user_id: str = field(default_factory=lambda: _env("IG_USER_ID"))
    page_id: str = field(default_factory=lambda: _env("IG_PAGE_ID"))
    page_token: str = field(default_factory=lambda: _env("IG_PAGE_ACCESS_TOKEN"))
    app_secret: str = field(default_factory=lambda: _env("META_APP_SECRET"))
    verify_token: str = field(default_factory=lambda: _env("WEBHOOK_VERIFY_TOKEN"))
    graph_api_version: str = field(default_factory=lambda: _env("GRAPH_API_VERSION", "v24.0"))

    # Как получать события Instagram: polling (бот сам опрашивает API, порты не нужны) или webhook
    ig_mode: str = field(default_factory=lambda: _env("IG_MODE", "polling").lower())
    poll_interval: float = field(default_factory=lambda: float(_env("POLL_INTERVAL", "20")))

    # Веб-сервер для вебхуков (только IG_MODE=webhook)
    host: str = field(default_factory=lambda: _env("WEBHOOK_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(_env("PORT", "8080")))
    webhook_path: str = field(default_factory=lambda: _env("WEBHOOK_PATH", "/webhook"))

    # Поведение
    ai_replies: bool = field(default_factory=lambda: _env("AI_REPLIES", "false").lower() in ("1", "true", "yes"))
    claude_model: str = field(default_factory=lambda: _env("RESPONDER_MODEL") or _env("CLAUDE_MODEL", "claude-opus-5-5"))
    ai_effort: str = field(default_factory=lambda: _env("RESPONDER_EFFORT", "medium"))
    debounce_seconds: float = field(default_factory=lambda: float(_env("DEBOUNCE_SECONDS", "5")))
    human_pause_hours: float = field(default_factory=lambda: float(_env("HUMAN_PAUSE_HOURS", "12")))
    rule_repeat_hours: float = field(default_factory=lambda: float(_env("RULE_REPEAT_HOURS", "12")))
    notify_all: bool = field(default_factory=lambda: _env("NOTIFY_ALL_REPLIES", "false").lower() in ("1", "true", "yes"))
    db_path: Path = field(default_factory=lambda: ROOT / _env("RESPONDER_DB_PATH", "data/responder.db"))
    rules_path: Path = field(default_factory=lambda: ROOT / _env("REPLIES_PATH", "replies.yaml"))
    faq_path: Path = field(default_factory=lambda: ROOT / _env("FAQ_PATH", "faq.md"))


def load_faq(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""
