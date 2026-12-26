"""Загрузка данных из файла: проверка каждого поля и объединение с тем, что есть.

Файл приходит от человека, а документ потом рисует страница, поэтому берём
только известные поля известных типов. Формат тот же, что у приложения в
Telegram, — его выгрузка загружается как есть.
"""

from __future__ import annotations

import re
import time
from datetime import date
from typing import Any

from .db import empty_state
from .tasks import uid

ID = re.compile(r"[\w.-]{1,64}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
MEALS = ("breakfast", "lunch", "dinner")
EAT = (*MEALS, "snack")
ITEMS = ("sweet", "flour")
LEVELS = ("none", "some", "over")


def _day(v: object) -> str | None:
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return None
    try:
        date.fromisoformat(v)
    except ValueError:
        return None
    return v


def _id(v: object) -> str | None:
    return v if isinstance(v, str) and ID.fullmatch(v) else None


def _int(v: object, low: int, high: int) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and low <= v <= high else None


def _text(v: object, limit: int) -> str:
    return v.strip()[:limit] if isinstance(v, str) else ""


def _days(v: object) -> list[tuple[str, Any]]:
    return [(k, x) for k, x in v.items() if _day(k)] if isinstance(v, dict) else []


def _task(x: object) -> dict | None:
    if not isinstance(x, dict) or not _text(x.get("text"), 300):
        return None
    done = x.get("done") is True
    day = _day(x.get("date"))
    task = {
        "id": _id(x.get("id")) or uid(),
        "text": _text(x["text"], 300),
        "date": day,
        "done": done,
        "doneDay": (_day(x.get("doneDay")) or day or date.today().isoformat()) if done else None,
        "created": _int(x.get("created"), 0, 10**14) or int(time.time() * 1000),
    }
    if x.get("repeat") == "monthly" and day:
        task["repeat"] = "monthly"
        task["repeatDay"] = _int(x.get("repeatDay"), 1, 31) or date.fromisoformat(day).day
        if _id(x.get("nextId")):
            task["nextId"] = x["nextId"]
    return task


def _habit(x: object) -> dict | None:
    if not isinstance(x, dict) or not _id(x.get("id")) or not _text(x.get("name"), 60):
        return None
    kind = "weekly" if x.get("kind") == "weekly" else "daily"
    habit = {
        "id": x["id"], "name": _text(x["name"], 60), "kind": kind,
        "start": _day(x.get("start")) or date.today().isoformat(), "stopped": _day(x.get("stopped")),
    }
    if isinstance(x.get("color"), str) and COLOR.fullmatch(x["color"]):
        habit["color"] = x["color"]
    if _text(x.get("note"), 120):
        habit["note"] = _text(x["note"], 120)
    if kind == "weekly":
        habit["goal"] = _int(x.get("goal"), 1, 7) or 1
        habit["options"] = [
            {"key": o["key"], "label": _text(o.get("label"), 40) or o["key"], "icon": _text(o.get("icon"), 8)}
            for o in (x.get("options") if isinstance(x.get("options"), list) else [])[:10]
            if isinstance(o, dict) and _id(o.get("key"))
        ] or [{"key": "done", "label": "Сделано", "icon": "✓"}]
    return habit


def _food(x: object) -> dict | None:
    if not isinstance(x, dict):
        return None
    out: dict[str, Any] = {k: x[k] for k in MEALS if x.get(k) in ("good", "bad")}
    out |= {k: x[k] for k in ITEMS if x.get(k) in LEVELS}  # отметка за день из прежних версий
    notes = x.get("notes") if isinstance(x.get("notes"), dict) else {}
    kept = {k: _text(notes.get(k), 120) for k in MEALS if _text(notes.get(k), 120)}
    if kept:
        out["notes"] = kept
    eaten: dict[str, Any] = {}
    for meal, v in (x["with"].items() if isinstance(x.get("with"), dict) else ()):
        if meal not in EAT:
            continue
        if isinstance(v, list):  # ещё более ранний формат: просто «ел»
            v = {k: "some" for k in v if k in ITEMS}
        if isinstance(v, dict):
            v = {k: v[k] for k in ITEMS if v.get(k) in LEVELS}
            if v:
                eaten[meal] = v
    if eaten:
        out["with"] = eaten
    return out or None


def clean(raw: object) -> dict[str, Any]:
    """Документ из файла. ValueError — это не выгрузка «Моих задач»."""
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):  # выгрузка этого сайта
        raw = raw["data"]
    if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), list):
        raise ValueError("Это не файл «Моих задач»: в нём нет списка задач")
    state = empty_state()
    seen: set[str] = set()
    for task in map(_task, raw["tasks"]):
        if task:
            if task["id"] in seen:
                task["id"] = uid() + str(len(seen))
            seen.add(task["id"])
            state["tasks"].append(task)
    habits = {h["id"]: h for h in map(_habit, raw["habits"] if isinstance(raw.get("habits"), list) else []) if h}
    state["habits"] = list(habits.values())
    for day, marks in _days(raw.get("log")):
        kept = {}
        for hid, v in marks.items() if isinstance(marks, dict) else ():
            if hid not in habits:
                continue
            if v is True and habits[hid]["kind"] == "daily":
                kept[hid] = True
            elif isinstance(v, list) and habits[hid]["kind"] == "weekly":
                keys = [k for k in v if _id(k)]
                if keys:
                    kept[hid] = keys
        if kept:
            state["log"][day] = kept
    for day, v in _days(raw.get("history")):
        total = _int(v.get("total"), 1, 10_000) if isinstance(v, dict) else None
        done = _int(v.get("done"), 0, 10_000) if isinstance(v, dict) else None
        if total is not None and done is not None:
            state["history"][day] = {"done": min(done, total), "total": total}
    for day, v in _days(raw.get("food")):
        food = _food(v)
        if food:
            state["food"][day] = food
    state["frozenUntil"] = _day(raw.get("frozenUntil"))
    return state


def merge(state: dict[str, Any], extra: dict[str, Any]) -> None:
    """Добавить `extra` к `state`. Что уже есть на сайте, остаётся как есть."""
    for key in ("tasks", "habits"):
        known = {x.get("id") for x in state[key]}
        state[key] += [x for x in extra[key] if x["id"] not in known]
    for key in ("log", "food"):
        for day, v in extra[key].items():
            state[key][day] = {**v, **state[key].get(day, {})}
    both = set(state["history"]) & set(extra["history"])
    state["history"] = {**extra["history"], **state["history"]}
    for day in both:
        # Один и тот же день в двух источниках: больший итог полнее.
        state["history"][day] = max(state["history"][day], extra["history"][day], key=lambda h: h["total"])
    days = [d for d in (state.get("frozenUntil"), extra["frozenUntil"]) if d]
    state["frozenUntil"] = max(days) if days else None
