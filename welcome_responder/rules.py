"""Правила «ключевое слово → готовый ответ» из replies.yaml."""

from __future__ import annotations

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
    comment_reply: str = ""   # публичный ответ под комментарием
    dm: str = ""              # сообщение в директ (на комментарий — приватным ответом)
    channels: tuple[str, ...] = CHANNELS
    notify: bool = False      # сообщить менеджеру в Telegram (горячая заявка)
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

    def matches(self, text: str) -> bool:
        t = normalize(text)
        return any(p.search(t) for p in self._patterns)


def find_rule(rules: list[Rule], text: str, channel: str) -> Rule | None:
    """Первое подходящее правило по порядку в файле."""
    for r in rules:
        if channel in r.channels and r.matches(text):
            return r
    return None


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
            comment_reply=str(item.get("comment_reply") or "").strip(),
            dm=str(item.get("dm") or "").strip(),
            channels=channels,
            notify=bool(item.get("notify", False)),
        ))
    return rules
