"""Мия 3.0: личная сводка дня «Мой день».

Собирает в одно короткое сообщение дату и приветствие по времени суток,
погоду в городе из настроек, открытые дела и свежие заметки, активные
напоминания, последние выученные уроки и последнюю сочинённую пьесу.
Погода — единственная сетевая часть; её сбой не ломает сводку.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Callable

log = logging.getLogger("briefing")

_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_WEEKDAYS = (
    "понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье",
)


def _now(now: Any = None) -> datetime:
    if now is None:
        return datetime.now()
    if callable(now):
        now = now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(float(now))
    try:
        return datetime.fromisoformat(str(now))
    except (TypeError, ValueError):
        return datetime.now()


def _cfg_value(cfg: Any, key: str, default: Any = None) -> Any:
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        return cfg.get(key, default)
    return getattr(cfg, key, default)


def greeting_for(dt: datetime) -> str:
    hour = dt.hour
    if 5 <= hour < 12:
        return "Доброе утро"
    if 12 <= hour < 18:
        return "Добрый день"
    if 18 <= hour < 23:
        return "Добрый вечер"
    return "Доброй ночи"


def format_date_ru(dt: datetime) -> str:
    return f"{dt.day} {_MONTHS[dt.month - 1]} {dt.year}, {_WEEKDAYS[dt.weekday()]}"


def _due_label(due: Any, dt: datetime) -> str:
    value = str(due or "").strip()
    if not value:
        return ""
    try:
        parsed = datetime.strptime(value[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return value
    today = dt.date()
    if parsed == today:
        return "сегодня"
    if parsed == today + timedelta(days=1):
        return "завтра"
    if parsed < today:
        return f"просрочено с {parsed.strftime('%d.%m')}"
    return parsed.strftime("%d.%m")


def _task_line(item: dict[str, Any], dt: datetime) -> str:
    text = str(item.get("text") or "").strip()
    extras: list[str] = []
    if str(item.get("priority")) == "high":
        extras.append("важно")
    due = _due_label(item.get("due"), dt)
    if due:
        extras.append(f"срок: {due}")
    suffix = f" ({', '.join(extras)})" if extras else ""
    return f"• ☐ {text}{suffix}"


def _reminder_time(when: float, dt: datetime) -> str:
    try:
        target = datetime.fromtimestamp(float(when))
    except (TypeError, ValueError, OSError):
        return "скоро"
    formatted = target.strftime("%H:%M")
    if target.date() != dt.date():
        formatted = target.strftime("%d.%m %H:%M")
    minutes = max(0, int(round((target - dt).total_seconds() / 60.0)))
    if 0 <= minutes <= 180:
        if minutes < 1:
            return f"меньше чем через минуту, в {formatted}"
        return f"через {minutes} мин., в {formatted}"
    return f"в {formatted}"


def _default_notes_store():
    from .notes import NotesStore

    return NotesStore()


def _default_lesson_store():
    from .learning import LessonStore

    return LessonStore()


def _default_reminders() -> list[tuple[float, str]]:
    try:
        from . import tools as tools_mod

        return list(tools_mod.ReminderHub.upcoming(limit=5))
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: reminders unavailable: %s", type(exc).__name__)
        return []


def _default_music() -> list[dict[str, Any]]:
    try:
        from ..music import list_compositions

        return list_compositions(limit=1)
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: music library unavailable: %s", type(exc).__name__)
        return []


def collect_briefing(
    *,
    cfg: Any = None,
    now: Any = None,
    notes_store: Any = None,
    lesson_store: Any = None,
    reminders: list | None = None,
    music_pieces: list[dict[str, Any]] | None = None,
    weather_provider: Callable[[str, int], str] | None = None,
    include_weather: bool = True,
    weather_timeout: float = 4.0,
) -> dict[str, Any]:
    """Gather structured data for the daily briefing (never sends or changes data)."""
    if cfg is None:
        try:
            from ..config import Config

            cfg = Config.load()
        except Exception as exc:  # noqa: BLE001
            log.debug("briefing: config unavailable: %s", type(exc).__name__)
            cfg = None
    dt = _now(now)
    city = str(_cfg_value(cfg, "city", "Москва") or "Москва").strip() or "Москва"
    data: dict[str, Any] = {
        "generated_at": dt,
        "greeting": greeting_for(dt),
        "date_line": format_date_ru(dt),
        "city": city,
        "weather": "",
        "weather_failed": False,
        "tasks": [],
        "notes": [],
        "reminders": [],
        "lessons": [],
        "music": None,
        "city_note": "",
    }

    # --- погода (необязательная сетевая часть)
    if include_weather and bool(_cfg_value(cfg, "weather_enabled", True)):
        try:
            if weather_provider is not None:
                weather_text = weather_provider(city, 2)
            else:
                from .weather import WeatherError, format_weather, get_weather

                forecast = get_weather(city, days=2, timeout=float(weather_timeout))
                weather_text = format_weather(forecast)
            if weather_text:
                data["weather"] = str(weather_text).strip()
            else:
                data["weather_failed"] = True
        except Exception as exc:  # noqa: BLE001
            # WeatherError и любые сбои сети не должны ломать сводку.
            log.info("briefing: weather skipped (%s)", type(exc).__name__)
            data["weather_failed"] = True

    # --- дела и заметки
    try:
        store = notes_store if notes_store is not None else _default_notes_store()
        try:
            data["tasks"] = [dict(item) for item in store.pending_tasks(limit=5)]
        except Exception:
            data["tasks"] = [dict(item) for item in store.list(kind="task", limit=5)]
        try:
            data["notes"] = [dict(item) for item in store.recent_notes(limit=3)]
        except Exception:
            data["notes"] = [
                dict(item) for item in store.list(kind="note", limit=3)
            ]
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: notes unavailable: %s", type(exc).__name__)

    # --- напоминания
    try:
        raw_reminders = reminders if reminders is not None else _default_reminders()
        normalized_reminders: list[tuple[float, str]] = []
        for item in raw_reminders or []:
            if isinstance(item, dict):
                when = item.get("when") or item.get("due") or 0.0
                label = str(item.get("label") or item.get("text") or "")
            else:
                try:
                    when, label = item[0], item[1]
                except (TypeError, IndexError, KeyError):
                    continue
            normalized_reminders.append((float(when or 0.0), str(label or "напоминание")))
        data["reminders"] = normalized_reminders[:5]
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: reminders unavailable: %s", type(exc).__name__)

    # --- свежие уроки
    try:
        lstore = lesson_store if lesson_store is not None else _default_lesson_store()
        data["lessons"] = [dict(item) for item in lstore.recent(limit=2)]
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: lessons unavailable: %s", type(exc).__name__)

    # --- последняя своя музыка
    try:
        pieces = music_pieces if music_pieces is not None else _default_music()
        if pieces:
            data["music"] = dict(pieces[0])
    except Exception as exc:  # noqa: BLE001
        log.debug("briefing: music unavailable: %s", type(exc).__name__)
    return data


def format_briefing(data: dict[str, Any]) -> str:
    """Turn collected data into a warm, readable Russian summary."""
    dt = _now(data.get("generated_at"))
    greeting = str(data.get("greeting") or greeting_for(dt))
    date_line = str(data.get("date_line") or format_date_ru(dt))
    parts: list[str] = [f"{greeting}! Сегодня {date_line}."]

    weather_text = str(data.get("weather") or "").strip()
    if weather_text:
        parts.append(weather_text if weather_text[-1:] in ".!?" else weather_text + ".")
    elif data.get("weather_failed"):
        parts.append("Погоду сейчас узнать не удалось — видимо, нет связи с сервисом.")

    tasks = list(data.get("tasks") or [])
    if tasks:
        header = f"Открытые дела ({len(tasks)}):"
        parts.append(header + "\n" + "\n".join(_task_line(item, dt) for item in tasks))
    else:
        parts.append("Открытых дел нет — можно выдохнуть.")

    notes = [
        item for item in (data.get("notes") or [])
        if str(item.get("text") or "").strip()
        and not any(str(item.get("id")) == str(t.get("id")) for t in tasks)
    ]
    if notes:
        parts.append("Заметки:\n" + "\n".join(f"• {item.get('text')}" for item in notes[:3]))

    reminders = list(data.get("reminders") or [])
    if reminders:
        lines = [
            f"• {_reminder_time(when, dt)} — {label}" for when, label in reminders[:4]
        ]
        parts.append("Напоминания:\n" + "\n".join(lines))

    lessons = [item for item in (data.get("lessons") or []) if item.get("text")]
    if lessons:
        parts.append("Недавно я выучила:\n" + "\n".join(f"• {item.get('text')}" for item in lessons[:2]))

    music = data.get("music")
    if isinstance(music, dict) and music.get("title"):
        parts.append(
            f"Моя последняя пьеса — «{music.get('title')}» "
            f"({music.get('style')}, {music.get('bpm')} bpm). "
            "Скажи «включи последнюю мелодию», и я поставлю её."
        )
    return "\n".join(parts)


def daily_briefing(
    *,
    cfg: Any = None,
    now: Any = None,
    notes_store: Any = None,
    lesson_store: Any = None,
    reminders: list | None = None,
    music_pieces: list[dict[str, Any]] | None = None,
    weather_provider: Callable[[str, int], str] | None = None,
    include_weather: bool = True,
    weather_timeout: float = 4.0,
) -> str:
    """Collect + format the daily briefing in one call."""
    data = collect_briefing(
        cfg=cfg,
        now=now,
        notes_store=notes_store,
        lesson_store=lesson_store,
        reminders=reminders,
        music_pieces=music_pieces,
        weather_provider=weather_provider,
        include_weather=include_weather,
        weather_timeout=weather_timeout,
    )
    return format_briefing(data)


__all__ = [
    "collect_briefing",
    "daily_briefing",
    "format_briefing",
    "format_date_ru",
    "greeting_for",
]
