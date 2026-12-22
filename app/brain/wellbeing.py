"""Мия 3.2: забота о себе — благодарности, трекер сна и разминка.

Три идеи в одном модуле:

* **Дневник благодарности** (``GRATITUDE_PATH`` = ``config/gratitude.json``):
  до 5 записей в день, у каждой ``date``, ``text`` (≤300 символов) и
  ``created`` (timestamp).  Повторные записи не заменяют друг друга.
* **Трекер сна** (``SLEEP_PATH`` = ``config/sleep.json``): одна запись на дату
  подъёма — ``date``, ``bedtime``, ``waketime``, ``duration_hours``.
  Времена хранятся в каноническом виде ``ЧЧ:ММ``; переход через полночь
  учитывается.
* **Разминка**: короткие текстовые инструкции для глаз (20/20/20) и мягкие
  движения для шеи, плеч и спины.  Без таймеров и медицинских обещаний.

Хранилища атомарные, потокобезопасные, терпимые к битому JSON.  ``handle``
никогда не бросает наружу и не логирует пользовательский текст.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("wellbeing")

GRATITUDE_PATH = ROOT / "config" / "gratitude.json"
SLEEP_PATH = ROOT / "config" / "sleep.json"

MAX_GRATITUDE_TEXT = 300
MIN_GRATITUDE_LEN = 4
MAX_GRATITUDES_PER_DAY = 5
GRATITUDE_WEEK_DAYS = 7

SLEEP_WEEK_DAYS = 7
SLEEP_OPTIONS_HOURS = (9.0, 8.0, 7.5)

PathLike = str | os.PathLike | None
NowFn = Callable[[], Any] | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")
_HANDLE_LOCK = threading.RLock()
_LETTER_RE = re.compile(r"[A-Za-zА-Яа-яЁё]")

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


class WellbeingError(ValueError):
    """Понятная пользователю ошибка команды заботы о себе."""


# ------------------------------------------------------------------ helpers
def _clean_text(value: Any, limit: int = MAX_GRATITUDE_TEXT) -> str:
    text = str(value or "").replace("\x00", " ")
    text = _CTRL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    text = text.strip("\"'«»„“” ")
    return text[:limit].strip()


def _date_key(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            pass
    raise WellbeingError("Дата должна быть в формате ГГГГ-ММ-ДД.")


def _coerce_moment(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
        try:
            return datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            pass
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.strip())
        except ValueError:
            pass
    return datetime.now()


def _now_from(now: Any) -> datetime | None:
    if now is None:
        return None
    return _coerce_moment(now)


def _now_with(now_fn: NowFn) -> datetime:
    if now_fn is None:
        return datetime.now()
    try:
        return _coerce_moment(now_fn())
    except Exception:  # noqa: BLE001
        return datetime.now()


def _date_ru(key: Any) -> str:
    try:
        parsed = date.fromisoformat(str(key)[:10])
        return f"{parsed.day} {_MONTHS_GEN[parsed.month - 1]}"
    except (TypeError, ValueError):
        return str(key or "")


def _clean_cmd(text: Any) -> str:
    raw = str(text or "").casefold().replace("ё", "е")
    raw = re.sub(r"[^a-zа-я0-9]+", " ", raw)
    raw = _POLITE_RE.sub(" ", raw)
    return " ".join(raw.split())


def _read_json_entries(path: Path) -> list[Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    items = data.get("entries") if isinstance(data, dict) else data
    return items if isinstance(items, list) else []


def _write_json(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"entries": entries}, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


# ------------------------------------------------------- дневник благодарности
class GratitudeStore:
    """Дневник благодарности: до 5 записей в день, атомарный JSON.

    ``path=None`` → текущее значение модульной константы ``GRATITUDE_PATH``.
    """

    def __init__(self, path: PathLike = None, now_fn: NowFn = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now_fn = now_fn
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(GRATITUDE_PATH)

    def _now(self) -> datetime:
        return _now_with(self._now_fn)

    def _read_locked(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in _read_json_entries(self.path):
            if not isinstance(item, dict):
                continue
            try:
                day = _date_key(item.get("date"))
            except WellbeingError:
                continue
            text = _clean_text(item.get("text"))
            if not text:
                continue
            try:
                created = float(item.get("created") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
            if not math.isfinite(created):
                created = 0.0
            out.append({"date": day, "text": text, "created": created})
        out.sort(key=lambda e: (e["date"], e["created"]))
        return out

    def _write_locked(self, entries: list[dict[str, Any]]) -> None:
        _write_json(self.path, entries)

    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._read_locked()]

    def count(self, day: Any = None) -> int:
        with self._lock:
            entries = self._read_locked()
            if day is None:
                return len(entries)
            key = _date_key(day)
            return sum(1 for e in entries if e["date"] == key)

    def for_day(self, day: Any = None) -> list[dict[str, Any]]:
        with self._lock:
            key = self._now().date().isoformat() if day is None else _date_key(day)
            return [dict(e) for e in self._read_locked() if e["date"] == key]

    def recent(self, days: int = GRATITUDE_WEEK_DAYS) -> list[dict[str, Any]]:
        try:
            span = max(1, min(int(days), 366))
        except (TypeError, ValueError):
            span = GRATITUDE_WEEK_DAYS
        with self._lock:
            today = self._now().date()
            start = today - timedelta(days=span - 1)
            out: list[dict[str, Any]] = []
            for entry in self._read_locked():
                try:
                    day = date.fromisoformat(entry["date"])
                except ValueError:
                    continue
                if start <= day <= today:
                    out.append(dict(entry))
            return out

    def add(self, text: Any, *, day: Any = None) -> dict[str, Any]:
        cleaned = _clean_text(text)
        if len(cleaned) < MIN_GRATITUDE_LEN or not _LETTER_RE.search(cleaned):
            raise WellbeingError(
                "Расскажи чуть подробнее, за что благодарность — хотя бы пару слов."
            )
        with self._lock:
            now = self._now()
            key = now.date().isoformat() if day is None else _date_key(day)
            entries = self._read_locked()
            if sum(1 for e in entries if e["date"] == key) >= MAX_GRATITUDES_PER_DAY:
                raise WellbeingError(
                    "На сегодня уже пять благодарностей — это замечательно! "
                    "Новую добавлю завтра."
                )
            entry = {"date": key, "text": cleaned, "created": now.timestamp()}
            entries.append(entry)
            entries.sort(key=lambda e: (e["date"], e["created"]))
            self._write_locked(entries)
            return dict(entry)

    def delete_day(self, day: Any = None) -> int:
        with self._lock:
            key = self._now().date().isoformat() if day is None else _date_key(day)
            entries = self._read_locked()
            kept = [e for e in entries if e["date"] != key]
            removed = len(entries) - len(kept)
            if removed:
                self._write_locked(kept)
            return removed

    def clear(self) -> int:
        with self._lock:
            removed = len(self._read_locked())
            self._write_locked([])
            return removed


_GRATITUDE_RECORD_RE = re.compile(
    r"^\s*(?:запиши|записать|добавь|добавить|внеси|внести)[,\s]+"
    r"(?:пожалуйста[,\s]+)?(?:в\s+дневник\s+)?благодарност(?:ь|и|ей)?\b\s*"
    r"(?:в\s+дневник\s*)?(?:[:—–-]\s*)?(?P<text>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_GRATITUDE_ALL_TRIGGERS = frozenset({
    "покажи благодарности", "мои благодарности", "благодарности",
    "дневник благодарности", "покажи дневник благодарности",
    "открой дневник благодарности", "покажи мои благодарности",
})
_GRATITUDE_INVITES = frozenset({
    "поблагодари день", "поблагодари этот день", "поблагодари сегодняшний день",
    "поблагодарим день", "поблагодарим этот день", "давай поблагодарим день",
    "давай поблагодарим этот день", "давай поблагодарим сегодняшний день",
    "что хорошего случилось сегодня", "что хорошего произошло сегодня",
    "что хорошего было сегодня", "что сегодня хорошего", "что сегодня хорошего случилось",
    "что хорошего случилось за день", "что хорошего сегодня случилось",
    "назови что хорошего случилось сегодня",
})
_GRATITUDE_INVITE_RE = re.compile(r"^(?:давай\s+)?поблагодарим?\b.*\bдень$")
_GRATITUDE_INVITE_REPLY = (
    "Давай поблагодарим этот день вместе. Что хорошего сегодня было — пусть даже "
    "маленькая мелочь? Напиши: «запиши благодарность: …»."
)
_GRATITUDE_CLARIFY = (
    "Расскажи чуть подробнее, за что благодарность. Например: "
    "«запиши благодарность: спасибо маме за поддержку»."
)


def _format_gratitude(entries: list[dict[str, Any]], title: str) -> str:
    lines = [title]
    current: str | None = None
    for entry in entries:
        if entry["date"] != current:
            current = entry["date"]
            lines.append(f"— {_date_ru(current)}:")
        lines.append(f"  • {entry['text']}")
    lines.append("Пусть это тёплое остаётся с тобой.")
    return "\n".join(lines)


def _gratitude_reply(entry: dict[str, Any], count_today: int) -> str:
    reply = f"Записала в дневник благодарности: «{entry['text']}». Пусть это тепло останется с тобой."
    if count_today >= MAX_GRATITUDES_PER_DAY:
        reply += " На сегодня уже пять благодарностей — замечательный день!"
    return reply


# ------------------------------------------------------------------ сон
_TIME_SPAN_RE = re.compile(r"(?<!\d)(\d{1,2})(?:(?:\s*[:.]\s*)(\d{1,2})|\s+(\d{2}))(?!\d)")
_TIME_INPUT_RE = re.compile(r"^(\d{1,2})(?:\s*[:\s]\s*(\d{1,2}))?$")


def _validate_hm(hour: int, minute: int) -> tuple[int, int]:
    if not (0 <= hour <= 23) or not (0 <= minute <= 59):
        raise WellbeingError(
            "Проверь время: часы должны быть от 0 до 23, минуты — от 0 до 59."
        )
    return hour, minute


def parse_time(value: Any) -> tuple[int, int]:
    """Разобрать время: ``23:30``, ``23.30``, ``23 30``, ``7`` или ``(7, 5)``."""
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            hour, minute = int(value[0]), int(value[1])
        except (TypeError, ValueError):
            raise WellbeingError("Время нужно указать в формате ЧЧ:ММ, например 23:30.") from None
        return _validate_hm(hour, minute)
    if isinstance(value, datetime):
        return value.hour, value.minute
    if hasattr(value, "hour") and hasattr(value, "minute") and not isinstance(value, (int, float)):
        return _validate_hm(int(value.hour), int(value.minute))
    text = str(value if value is not None else "").strip().replace(".", ":")
    match = _TIME_INPUT_RE.match(text)
    if not match:
        raise WellbeingError("Время нужно указать в формате ЧЧ:ММ, например 23:30.")
    return _validate_hm(int(match.group(1)), int(match.group(2) or 0))


def format_time(value: Any) -> str:
    """Каноническое время ``ЧЧ:ММ`` (с ведущим нулём) из кортежа/строки/минут."""
    if isinstance(value, int) and not isinstance(value, bool):
        total = value % (24 * 60)
        return f"{total // 60:02d}:{total % 60:02d}"
    hour, minute = parse_time(value)
    return f"{hour:02d}:{minute:02d}"


def display_time(value: Any) -> str:
    """Человеческий вид времени без ведущего нуля в часах: ``7:15``."""
    if isinstance(value, int) and not isinstance(value, bool):
        total = value % (24 * 60)
        return f"{total // 60}:{total % 60:02d}"
    hour, minute = parse_time(value)
    return f"{hour}:{minute:02d}"


def sleep_duration(bedtime: Any, waketime: Any) -> float:
    """Длительность сна в часах с учётом перехода через полночь."""
    bed_h, bed_m = parse_time(bedtime)
    wake_h, wake_m = parse_time(waketime)
    diff = (wake_h * 60 + wake_m) - (bed_h * 60 + bed_m)
    if diff == 0:
        raise WellbeingError("Время отхода и подъёма совпадают — проверь, пожалуйста.")
    if diff < 0:
        diff += 24 * 60
    return round(diff / 60.0, 2)


def format_duration(hours: Any) -> str:
    """7.75 → «7 ч 45 мин», 8.0 → «8 ч»."""
    try:
        value = float(hours)
    except (TypeError, ValueError):
        return "0 мин"
    if not math.isfinite(value) or value < 0:
        return "0 мин"
    total = int(round(value * 60))
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} ч {m} мин"
    if h:
        return f"{h} ч"
    return f"{m} мин"


def duration_text(hours: Any) -> str:
    """Человеческая длительность; для дробных часов добавляет десятичное значение."""
    try:
        value = float(hours)
    except (TypeError, ValueError):
        return format_duration(0)
    human = format_duration(value)
    if abs(value - round(value)) > 1e-9:
        decimal = f"{value:.2f}".rstrip("0").rstrip(".")
        return f"{human} ({decimal} ч)"
    return human


def _hours_label(hours: float) -> str:
    if abs(hours - round(hours)) < 1e-9:
        return f"{int(round(hours))} ч"
    return f"{hours:.1f} ч"


def bedtime_options(
    wake: Any, durations: tuple[float, ...] = SLEEP_OPTIONS_HOURS
) -> list[dict[str, Any]]:
    """Варианты времени отхода, чтобы встать в ``wake`` (9, 8 и 7.5 часов)."""
    wake_h, wake_m = parse_time(wake)
    wake_minutes = wake_h * 60 + wake_m
    options: list[dict[str, Any]] = []
    for hours in durations:
        bed_minutes = int(round(wake_minutes - float(hours) * 60)) % (24 * 60)
        options.append({
            "time": display_time(bed_minutes),
            "time_24": format_time(bed_minutes),
            "hours": float(hours),
        })
    return options


def _find_time_matches(text: Any) -> list[tuple[int, int]]:
    raw = str(text or "").casefold().replace("ё", "е")
    found: list[tuple[int, int]] = []
    for match in _TIME_SPAN_RE.finditer(raw):
        hour = int(match.group(1))
        minute = int(match.group(2) if match.group(2) is not None else match.group(3))
        found.append((hour, minute))
    return found


def _extract_times(text: Any) -> list[tuple[int, int]]:
    return [_validate_hm(h, m) for h, m in _find_time_matches(text)]


def sleep_comment(average: float | None) -> str:
    if average is None:
        return ""
    if average >= 8:
        return "Кажется, неделя была сонной и доброй."
    if average >= 7:
        return "В целом ночи были спокойными."
    if average >= 6:
        return "Сон был разным, но в среднем неплохим."
    return "В среднем получалось меньше шести часов — пусть будет больше спокойных ночей."


def _is_bed_cue(token: str) -> bool:
    return (
        token in {"сон", "сна", "сном", "сне", "лег"}
        or token.startswith(("спал", "легл", "лож", "уснул", "заснул"))
    )


def _is_wake_cue(token: str) -> bool:
    return token.startswith(("встал", "проснул", "подъем"))


class SleepStore:
    """Трекер сна: одна запись на дату подъёма, атомарный JSON."""

    def __init__(self, path: PathLike = None, now_fn: NowFn = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now_fn = now_fn
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(SLEEP_PATH)

    def _now(self) -> datetime:
        return _now_with(self._now_fn)

    def _read_locked(self) -> list[dict[str, Any]]:
        by_date: dict[str, dict[str, Any]] = {}
        for item in _read_json_entries(self.path):
            if not isinstance(item, dict):
                continue
            try:
                day = _date_key(item.get("date"))
                bed_h, bed_m = parse_time(item.get("bedtime"))
                wake_h, wake_m = parse_time(item.get("waketime"))
                duration = sleep_duration((bed_h, bed_m), (wake_h, wake_m))
            except (WellbeingError, TypeError, ValueError):
                continue
            by_date[day] = {
                "date": day,
                "bedtime": f"{bed_h:02d}:{bed_m:02d}",
                "waketime": f"{wake_h:02d}:{wake_m:02d}",
                "duration_hours": duration,
            }
        return [by_date[day] for day in sorted(by_date)]

    def _write_locked(self, entries: list[dict[str, Any]]) -> None:
        _write_json(self.path, entries)

    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._read_locked()]

    def count(self) -> int:
        with self._lock:
            return len(self._read_locked())

    def get(self, day: Any = None) -> dict[str, Any] | None:
        with self._lock:
            key = self._now().date().isoformat() if day is None else _date_key(day)
            for entry in self._read_locked():
                if entry["date"] == key:
                    return dict(entry)
            return None

    def today(self) -> dict[str, Any] | None:
        return self.get(None)

    def record(self, bedtime: Any, waketime: Any, *, day: Any = None) -> dict[str, Any]:
        bed_h, bed_m = parse_time(bedtime)
        wake_h, wake_m = parse_time(waketime)
        duration = sleep_duration((bed_h, bed_m), (wake_h, wake_m))
        with self._lock:
            key = self._now().date().isoformat() if day is None else _date_key(day)
            entry = {
                "date": key,
                "bedtime": f"{bed_h:02d}:{bed_m:02d}",
                "waketime": f"{wake_h:02d}:{wake_m:02d}",
                "duration_hours": duration,
            }
            entries = [e for e in self._read_locked() if e["date"] != key]
            entries.append(entry)
            entries.sort(key=lambda e: e["date"])
            self._write_locked(entries)
            return dict(entry)

    def delete(self, day: Any = None) -> bool:
        with self._lock:
            key = self._now().date().isoformat() if day is None else _date_key(day)
            entries = self._read_locked()
            kept = [e for e in entries if e["date"] != key]
            if len(kept) == len(entries):
                return False
            self._write_locked(kept)
            return True

    def clear(self) -> int:
        with self._lock:
            removed = len(self._read_locked())
            self._write_locked([])
            return removed

    def week_stats(self, days: int = SLEEP_WEEK_DAYS) -> dict[str, Any]:
        try:
            span = max(1, min(int(days), 366))
        except (TypeError, ValueError):
            span = SLEEP_WEEK_DAYS
        with self._lock:
            today = self._now().date()
            start = today - timedelta(days=span - 1)
            entries = self._read_locked()
            window: list[dict[str, Any]] = []
            for entry in entries:
                try:
                    day = date.fromisoformat(entry["date"])
                except ValueError:
                    continue
                if start <= day <= today:
                    window.append(entry)
            average = (
                round(sum(e["duration_hours"] for e in window) / len(window), 2)
                if window else None
            )
            best = max(window, key=lambda e: (e["duration_hours"], e["date"])) if window else None
            worst = min(window, key=lambda e: (e["duration_hours"], e["date"])) if window else None
            return {
                "days": span,
                "start": start.isoformat(),
                "end": today.isoformat(),
                "count": len(window),
                "average": average,
                "best": dict(best) if best else None,
                "worst": dict(worst) if worst else None,
                "entries": [dict(e) for e in window],
                "comment": sleep_comment(average),
            }


# ------------------------------------------------------------------ разминка
EYES_REPLY = (
    "Перерыв для глаз по правилу 20/20/20: каждые 20 минут смотри 20 секунд вдаль, "
    "примерно на 6 метров, и мягко поморгай. Можно медленно перевести взгляд влево-вправо "
    "и снова вдаль. Повтори пару раз — это простая пауза для глаз, а не лечение."
)
BODY_REPLY = (
    "Короткая мягкая разминка, без резких движений:\n"
    "1. Медленно подними плечи к ушам на вдохе и плавно опусти на выдохе — 5 раз.\n"
    "2. Наклони голову к правому плечу, задержись на спокойном вдохе, затем к левому.\n"
    "3. Плавно поверни голову вправо, потом влево — в удобном для тебя диапазоне.\n"
    "4. Обними себя за плечи и мягко потянись лопатками назад.\n"
    "5. На вдохе подними руки вверх и потянись, на выдохе опусти.\n"
    "Если больно или чувствуется головокружение — остановись."
)


def _is_eyes_command(cmd: str) -> bool:
    if "20 20 20" in cmd or cmd == "правило 20 20 20":
        return True
    if "глаз" not in cmd:
        return False
    return any(
        word in cmd
        for word in ("разомн", "перерыв", "зарядк", "гимнастик",
                     "отдохн", "устал", "разминк", "пауза")
    )


def _is_body_command(cmd: str) -> bool:
    if cmd in {
        "разомнись", "разомнитесь", "разминка", "зарядка", "сделаем разминку",
        "сделай разминку", "давай разомнемся", "разомнемся", "проведем разминку",
        "давай разомнемся немного", "мини разминка",
    }:
        return True
    if any(word in cmd for word in ("шея", "шею", "шеи", "плеч", "спин", "осанк", "корпус")):
        return any(word in cmd for word in ("разомн", "разминк", "зарядк", "затекл", "устал", "потянут"))
    return False


# ------------------------------------------------------------------ handle
def _now_reply_gratitude(store: GratitudeStore, entries: list[dict[str, Any]], title: str, empty: str) -> str:
    if not entries:
        return empty
    return _format_gratitude(entries, title)


def _handle_sleep(text: str, cmd: str, now_value: datetime | None) -> str | None:
    store = SleepStore(now_fn=(lambda: now_value) if now_value is not None else None)

    # «во сколько лечь, чтобы встать в 7:00?»
    if re.search(
        r"\b(?:во\s+сколько|когда)\b.*\b(?:лечь|ложиться|идти\s+спать|отправиться\s+спать)\b"
        r".*\b(?:встать|вставать|проснуться|просыпаться|встану)\b", cmd
    ) or re.search(
        r"\b(?:во\s+сколько|когда)\b.*\b(?:встать|вставать|проснуться|просыпаться|встану)\b"
        r".*\b(?:лечь|ложиться)\b", cmd
    ):
        times = _extract_times(text)
        if not times:
            return (
                "Напиши время подъёма, и я подскажу, во сколько лечь. "
                "Например: «во сколько лечь, чтобы встать в 7:00?»"
            )
        wake = times[0]
        options = bedtime_options(wake)
        first, second, third = options[0], options[1], options[2]
        return (
            f"Чтобы встать в {display_time(wake)}, можно лечь в {first['time']} "
            f"({_hours_label(first['hours'])} сна), в {second['time']} "
            f"({_hours_label(second['hours'])}) или в {third['time']} "
            f"({_hours_label(third['hours'])}). Это ориентир — выбирай по своему самочувствию."
        )

    sleep_words = ("сон", "сна", "сном", "сне", "спал", "спала", "спали")

    # «статистика сна за неделю»
    if (
        ("статистик" in cmd and any(w in cmd.split() for w in sleep_words))
        or ("недел" in cmd and any(w in cmd.split() for w in sleep_words))
        or (("за последние 7" in cmd or "за 7 дней" in cmd) and any(w in cmd.split() for w in sleep_words))
    ):
        stats = store.week_stats()
        if stats["count"] == 0:
            return (
                "За последние 7 дней записей сна нет. Запиши, например: "
                "«я лёг в 23:30, встал в 7:15»."
            )
        best = stats["best"]
        worst = stats["worst"]
        return (
            f"Сон за неделю: ночей {stats['count']}, в среднем {duration_text(stats['average'])}. "
            f"Лучший сон — {duration_text(best['duration_hours'])} ({_date_ru(best['date'])}), "
            f"самый короткий — {duration_text(worst['duration_hours'])} ({_date_ru(worst['date'])}). "
            f"{stats['comment']}"
        )

    # «сколько я спал сегодня?»
    if re.fullmatch(
        r"(?:скажи\s+|подскажи\s+)?(?:сколько(?:\s+часов)?\s+я\s+спал[аи]?"
        r"|как\s+я\s+спал[аи]?|сколько\s+длилс\w*\s+мой\s+сон|как\s+мой\s+сон"
        r"|какой\s+у\s+меня\s+сон|покажи\s+мой\s+сон|мой\s+сон(?:\s+сегодня)?)"
        r"(?:\s+(?:сегодня|ночью|сейчас|прошлой\s+ночью))?",
        cmd,
    ):
        entry = store.today()
        if entry is None:
            return (
                "Ты ещё не записывал(а) сон за сегодня. Например: "
                "«я лёг в 23:30, встал в 7:15»."
            )
        reply = (
            f"Сегодня ты спал(а) с {display_time(entry['bedtime'])} до "
            f"{display_time(entry['waketime'])} — {duration_text(entry['duration_hours'])}."
        )
        if entry["duration_hours"] < 6:
            reply += " Получилось меньше шести часов — пусть день будет к тебе помягче."
        return reply

    tokens = cmd.split()
    has_bed = any(_is_bed_cue(t) for t in tokens)
    has_wake = any(_is_wake_cue(t) for t in tokens)
    raw_times = _find_time_matches(text)

    if (has_bed or has_wake) and len(raw_times) >= 2:
        times = _extract_times(text)
        bed_idx = next((i for i, t in enumerate(tokens) if _is_bed_cue(t)), None)
        wake_idx = next((i for i, t in enumerate(tokens) if _is_wake_cue(t)), None)
        if bed_idx is not None and wake_idx is not None and wake_idx < bed_idx:
            bedtime, waketime = times[1], times[0]
        else:
            bedtime, waketime = times[0], times[1]
        entry = store.record(bedtime, waketime)
        hours = entry["duration_hours"]
        reply = (
            f"Записала сон: {display_time(entry['bedtime'])}–{display_time(entry['waketime'])}, "
            f"{duration_text(hours)}."
        )
        if hours < 6:
            reply += " Получилось меньше шести часов — пусть сегодня будет больше тепла и спокойствия."
        elif hours >= 8:
            reply += " Здорово, что ночь была такой долгой!"
        else:
            reply += " Пусть день пройдёт мягко."
        return reply

    if (has_bed or has_wake) and len(raw_times) == 1:
        return (
            "Чтобы записать сон, нужны два времени: во сколько ты лёг(ла) и во сколько встал(а). "
            "Например: «я лёг в 23:30, встал в 7:15»."
        )
    return None


def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать команду заботы о себе; ``None`` — фраза не наша."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        cmd = _clean_cmd(text)
        if not cmd:
            return None
        now_value = _now_from(now)

        # --- разминка (без хранилищ)
        if _is_eyes_command(cmd):
            return EYES_REPLY
        if _is_body_command(cmd):
            return BODY_REPLY

        # --- благодарности
        if cmd in _GRATITUDE_INVITES or _GRATITUDE_INVITE_RE.match(cmd) or (
            cmd.startswith("что хорошего") and any(w in cmd for w in ("сегодня", "случилось", "было", "день"))
        ):
            return _GRATITUDE_INVITE_REPLY

        record_match = _GRATITUDE_RECORD_RE.match(text)
        if record_match:
            raw_text = _clean_text(record_match.group("text"))
            if len(raw_text) < MIN_GRATITUDE_LEN or not _LETTER_RE.search(raw_text):
                return _GRATITUDE_CLARIFY
            store = GratitudeStore(now_fn=(lambda: now_value) if now_value is not None else None)
            with _HANDLE_LOCK:
                try:
                    entry = store.add(raw_text)
                except WellbeingError as exc:
                    return str(exc)
                count_today = len(store.for_day())
            return _gratitude_reply(entry, count_today)

        if "благодарност" in cmd:
            store = GratitudeStore(now_fn=(lambda: now_value) if now_value is not None else None)
            with _HANDLE_LOCK:
                if "сегодня" in cmd:
                    entries = store.for_day()
                    return _now_reply_gratitude(
                        store, entries, "Благодарности за сегодня:",
                        "Сегодня ты ещё не записывал(а) благодарности. Что хорошего случилось? "
                        "Напиши: «запиши благодарность: …».",
                    )
                if (
                    "недел" in cmd
                    or "за последние" in cmd or "за 7" in cmd or "семь дней" in cmd
                    or cmd in _GRATITUDE_ALL_TRIGGERS
                ):
                    entries = store.recent(GRATITUDE_WEEK_DAYS)
                    return _now_reply_gratitude(
                        store, entries, "Благодарности за неделю:",
                        "За последние семь дней записей благодарности пока нет. "
                        "Самое время начать: «запиши благодарность: …».",
                    )

        # --- сон
        sleep_reply = _handle_sleep(text, cmd, now_value)
        if sleep_reply is not None:
            return sleep_reply

        return None
    except WellbeingError as exc:
        return str(exc) or "Не получилось разобрать команду."
    except OSError:
        return "Не получилось сохранить запись. Попробуй ещё раз чуть позже."
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("wellbeing handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "WellbeingError", "GRATITUDE_PATH", "SLEEP_PATH", "MAX_GRATITUDE_TEXT",
    "MIN_GRATITUDE_LEN", "MAX_GRATITUDES_PER_DAY", "SLEEP_WEEK_DAYS",
    "SLEEP_OPTIONS_HOURS", "GratitudeStore", "SleepStore", "parse_time",
    "format_time", "display_time", "sleep_duration", "format_duration",
    "duration_text", "bedtime_options", "sleep_comment", "EYES_REPLY", "BODY_REPLY",
    "handle",
]
