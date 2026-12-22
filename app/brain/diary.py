"""Мия 3.0: «Дневник Мии» — одна короткая личная строка в день.

Идею предложил translate-dev: Мия раз в день пишет от первого лица одну
фразу о своём дне.  Строка рождается локально из реальных событий (сколько
уроков выучено, что сочинено, какие дела закрыты) и сохраняется в
``config/diary.json``.  Запись одна на дату; дневник можно показать.
"""
from __future__ import annotations

import json
import logging
import os
import random
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("diary")

DIARY_PATH = ROOT / "config" / "diary.json"
MAX_ENTRIES = 120
PathLike = str | os.PathLike | None

_MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_ENDINGS = (
    "Кажется, день был не зря.",
    "Мне нравится, когда мы делаем это вместе.",
    "Завтра постараюсь быть ещё чуть внимательнее.",
    "Иногда самые важные вещи — тихие.",
    "Я всё чаще узнаю в себе что-то новое.",
    "Спасибо, что ты рядом.",
)
_QUIET = (
    "Сегодня было тихо, и это тоже хорошо.",
    "Сегодня я больше слушала, чем говорила.",
    "День прошёл спокойно: я собирала мысли и ждала новой задачи.",
    "Ничего громкого не случилось — просто была рядом.",
)


def _clean_text(value: Any, limit: int = 320) -> str:
    import re

    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].strip()


def _as_dt(now: Any = None) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(float(now))
    try:
        return datetime.fromisoformat(str(now))
    except (TypeError, ValueError):
        return datetime.now()


def _date_key(value: Any = None) -> str:
    if value is None:
        return datetime.now().date().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            pass
    return datetime.now().date().isoformat()


def _date_label(key: str) -> str:
    try:
        parsed = date.fromisoformat(key)
        return f"{parsed.day} {_MONTHS[parsed.month - 1]}"
    except (TypeError, ValueError):
        return str(key or "сегодня")


def _same_day(ts: Any, target: date) -> bool:
    try:
        return datetime.fromtimestamp(float(ts)).date() == target
    except (TypeError, ValueError, OSError, OverflowError):
        return False


# --------------------------------------------------------------------- store
class DiaryStore:
    """Tolerant JSON store: one entry per date, atomic writes, thread-safe."""

    def __init__(self, path: PathLike = None, *, now_fn: Callable[[], float] | None = None,
                 max_entries: int = MAX_ENTRIES) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time
        try:
            self.max_entries = max(5, int(max_entries))
        except (TypeError, ValueError):
            self.max_entries = MAX_ENTRIES
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(DIARY_PATH)

    def _read_locked(self) -> list[dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("cannot read diary: %s", exc.__class__.__name__)
            return []
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            log.warning("diary file is not valid JSON; ignoring")
            return []
        items = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            day = _date_key(item.get("date") or item.get("day") or "")
            text = _clean_text(item.get("text"), 700)
            if not text or day in seen:
                continue
            seen.add(day)
            try:
                created = float(item.get("created") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            out.append({"date": day, "text": text, "created": created})
        return out

    def _write_locked(self, items: list[dict[str, Any]]) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "entries": items}, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            items = self._read_locked()
        return [dict(item) for item in sorted(items, key=lambda x: x["date"], reverse=True)]

    def today(self, now: Any = None) -> dict[str, Any] | None:
        key = _date_key(now)
        with self._lock:
            for item in self._read_locked():
                if item["date"] == key:
                    return dict(item)
        return None

    def add(self, text: Any, date_value: Any = None) -> tuple[dict[str, Any] | None, bool]:
        cleaned = _clean_text(text)
        if not cleaned:
            return None, False
        key = _date_key(date_value)
        with self._lock:
            items = self._read_locked()
            for existing in items:
                if existing["date"] == key:
                    return dict(existing), False
            entry = {"date": key, "text": cleaned, "created": float(self._now())}
            items.append(entry)
            items.sort(key=lambda x: x["date"])
            if len(items) > self.max_entries:
                items = items[-self.max_entries :]
            self._write_locked(items)
            return dict(entry), True

    def rewrite(self, text: Any, date_value: Any = None) -> bool:
        """Заменить запись дня: живой текст вместо строчки со статистикой."""
        cleaned = _clean_text(text, 700)
        if not cleaned:
            return False
        key = _date_key(date_value)
        with self._lock:
            items = [item for item in self._read_locked() if item["date"] != key]
            items.append({"date": key, "text": cleaned, "created": float(self._now())})
            items.sort(key=lambda x: x["date"])
            self._write_locked(items[-self.max_entries :])
        return True

    def recent(self, limit: int = 7) -> list[dict[str, Any]]:
        try:
            limit_i = max(0, int(limit))
        except (TypeError, ValueError):
            limit_i = 7
        items = self.load()
        items.sort(key=lambda x: x["date"], reverse=True)
        return items[:limit_i]

    def clear(self) -> int:
        with self._lock:
            items = self._read_locked()
            if items:
                self._write_locked([])
            return len(items)


# --------------------------------------------------------------- day's line
def collect_stats(dt: datetime, *, lesson_store: Any = None, notes_store: Any = None,
                  music_pieces: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Gather gentle facts for today's line (never raises)."""
    target = dt.date()
    stats: dict[str, Any] = {
        "lessons_today": 0, "tasks_done_today": 0, "open_tasks": 0,
        "music_today": 0, "latest_music_title": "",
    }
    try:
        if lesson_store is None:
            from .learning import LessonStore

            lesson_store = LessonStore()
        stats["lessons_today"] = sum(
            1 for item in lesson_store.load()
            if item.get("source") == "auto" and _same_day(item.get("created") or item.get("ts"), target)
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("diary: lessons unavailable: %s", type(exc).__name__)
    try:
        if notes_store is None:
            from .notes import NotesStore

            notes_store = NotesStore()
        all_items = notes_store.list(include_done=True, limit=200)
        stats["tasks_done_today"] = sum(
            1 for item in all_items
            if item.get("kind") == "task" and item.get("done") and _same_day(item.get("done_at"), target)
        )
        stats["open_tasks"] = sum(
            1 for item in all_items if item.get("kind") == "task" and not item.get("done")
        )
    except Exception as exc:  # noqa: BLE001
        log.debug("diary: notes unavailable: %s", type(exc).__name__)
    try:
        if music_pieces is None:
            from ..music import list_compositions

            music_pieces = list_compositions(limit=100)
        todays = [item for item in music_pieces if _same_day(item.get("created"), target)]
        stats["music_today"] = len(todays)
        if todays:
            stats["latest_music_title"] = str(todays[0].get("title") or "")
    except Exception as exc:  # noqa: BLE001
        log.debug("diary: music unavailable: %s", type(exc).__name__)
    return stats


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def generate_line(dt: datetime, stats: dict[str, Any] | None = None) -> str:
    """Сочинить одну короткую строку от первого лица (детерминировано по дню и фактам)."""
    stats = stats or {}
    lessons = int(stats.get("lessons_today") or 0)
    music = int(stats.get("music_today") or 0)
    done = int(stats.get("tasks_done_today") or 0)
    open_tasks = int(stats.get("open_tasks") or 0)
    title = str(stats.get("latest_music_title") or "").strip()
    seed = dt.toordinal() * 7919 + lessons * 131 + music * 17 + done * 31 + open_tasks * 7
    rng = random.Random(seed)

    pieces: list[str] = []
    if lessons:
        pieces.append(
            f"я выучила {lessons} {_plural(lessons, 'новый урок', 'новых урока', 'новых уроков')}"
        )
    if music:
        melody = f"«{title}»" if title else "новую мелодию"
        pieces.append(f"сочинила {melody}" if not title else f"сочинила {melody}")
    if done:
        pieces.append(
            f"мы закрыли {done} {_plural(done, 'дело', 'дела', 'дел')}"
        )

    if pieces:
        text = "Сегодня " + ", ".join(pieces) + "."
        if open_tasks == 0:
            text += " Список дел пуст — редкая роскошь."
        elif open_tasks > 2:
            text += f" Впереди ещё {open_tasks} {_plural(open_tasks, 'дело', 'дела', 'дел')} — потихоньку разберёмся."
        text += " " + rng.choice(_ENDINGS)
    else:
        text = rng.choice(_QUIET) + " " + rng.choice(_ENDINGS)
    return _clean_text(text)


def daily_line(
    *,
    now: Any = None,
    store: DiaryStore | None = None,
    stats_provider: Callable[[datetime], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return today's diary entry, creating it exactly once per day."""
    dt = _as_dt(now)
    store = store or DiaryStore()
    existing = store.today(dt)
    if existing is not None:
        return existing
    stats = stats_provider(dt) if stats_provider is not None else collect_stats(dt)
    text = generate_line(dt, stats)
    entry, _created = store.add(text, date_value=dt.date())
    if entry is None:
        # Защитный путь: даже при сбое хранилища возвращаем строку дня.
        return {"date": dt.date().isoformat(), "text": text, "created": 0.0}
    return entry


def format_diary(store: DiaryStore | None = None, limit: int = 5) -> str:
    store = store or DiaryStore()
    entries = store.recent(limit=limit)
    if not entries:
        return "Мой дневник пока пуст. Спроси меня «что у тебя на душе?» — и я запишу первую строку."
    lines = ["Мой дневник:"]
    for item in entries:
        lines.append(f"• {_date_label(item['date'])} — {item['text']}")
    return "\n".join(lines)


def diary_answer(
    action: str = "today",
    *,
    now: Any = None,
    store: DiaryStore | None = None,
    stats_provider: Callable[[datetime], dict[str, Any]] | None = None,
    limit: int = 5,
) -> str:
    store = store or DiaryStore()
    act = str(action or "today").strip().lower()
    if act in ("history", "list", "show", "recent", "история", "показать"):
        return format_diary(store, limit=limit)
    entry = daily_line(now=now, store=store, stats_provider=stats_provider)
    return f"Запись в моём дневнике за {_date_label(entry['date'])}: {entry['text']}"


__all__ = [
    "DIARY_PATH", "DiaryStore", "collect_stats", "daily_line", "diary_answer",
    "format_diary", "generate_line",
]
