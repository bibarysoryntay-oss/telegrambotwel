"""Правила «ключевое слово → готовый ответ» из replies.yaml."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

CHANNELS = ("comments", "messages")


def normalize(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Rule:
    name: str
    keywords: list[str]
    comment_reply: str | list[str] = ""   # публичный ответ под комментарием (или список — выбирается случайно)
    dm: str = ""              # сообщение в директ (на комментарий — приватным ответом)
    channels: tuple[str, ...] = CHANNELS
    notify: bool = False      # сообщить менеджеру в Telegram (горячая заявка)
    direction: str = ""       # как подписать направление в заявке (по умолчанию — name)
    dm_delay: float = 0       # сек: ответить в директ не сразу (только когда клиент сам написал в директ)
    _patterns: list[re.Pattern] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._patterns = []
        for kw in self.keywords:
            kw = normalize(str(kw))
            if not kw:
                continue
            # Слово/фраза целиком: «цена» найдётся в «а цена какая?», но не в «оценка».
            # «+» найдётся в «+» и «+++», но не в «+7 777…» и не в «2+2».
            self._patterns.append(re.compile(rf"(?<!\w){re.escape(kw)}(?!\w)"))

    def comment_text(self) -> str:
        if isinstance(self.comment_reply, list):
            options = [x for x in self.comment_reply if x]
            return random.choice(options) if options else ""
        return self.comment_reply

    def matches(self, text: str) -> bool:
        t = normalize(text)
        return any(p.search(t) for p in self._patterns)


def find_rule(rules: list[Rule], text: str, channel: str) -> Rule | None:
    """Первое подходящее правило по порядку в файле."""
    for r in rules:
        if channel in r.channels and r.matches(text):
            return r
    return None


def _texts(value) -> str | list[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return str(value or "").strip()


def load_rules(path: Path) -> list[Rule]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rules: list[Rule] = []
    for i, item in enumerate(data.get("rules", []) or []):
        kws = item.get("keywords") or []
        if isinstance(kws, str):
            kws = [kws]
        only = item.get("only")
        channels = (only,) if only in CHANNELS else CHANNELS
        rules.append(Rule(
            name=str(item.get("name") or f"правило {i + 1}"),
            keywords=[str(k) for k in kws],
            comment_reply=_texts(item.get("comment_reply")),
            dm=str(item.get("dm") or "").strip(),
            channels=channels,
            notify=bool(item.get("notify", False)),
            dm_delay=float(item.get("dm_delay") or 0),
            direction=str(item.get("direction") or "").strip(),
        ))
    return rules


DEFAULT_PHONE_REPLY = "Спасибо! Номер получили, менеджер свяжется с вами в ближайшее время 🙌"

_PHONE_RE = re.compile(r"(?<!\d)\+?\d[\d\s\-()]{8,16}\d(?!\d)")


def find_phone(text: str) -> str:
    """Номер телефона из текста: «8 777 123 45 67», «+7(777)1234567», «+998 90 123 45 67»."""
    for m in _PHONE_RE.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group())
        if len(digits) == 11 and digits[0] in "78":
            return "+7" + digits[1:]
        if len(digits) == 10 and digits[0] == "7":   # 777 123 45 67 без кода страны
            return "+7" + digits
        if 11 <= len(digits) <= 13:
            return "+" + digits
    return ""


def load_phone_reply(path: Path) -> str:
    if not path.exists():
        return DEFAULT_PHONE_REPLY
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return str(data.get("phone_reply") or DEFAULT_PHONE_REPLY).strip()
