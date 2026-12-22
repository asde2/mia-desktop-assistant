"""Мия 3.1: трекер настроения — одна запись на дату в ``config/mood.json``.

Шкала 1..10, можно числом («моё настроение 7», «настроение 8 из 10») или
словом («настроение отличное», «у меня сегодня прекрасное настроение»).
Хранилище :class:`MoodStore` атомарное, потокобезопасное и терпимое к битому
JSON; путь — модульная константа :data:`MOOD_PATH` (её можно подменить в
тестах).  Команды «как моё настроение», «настроение за неделю» и удаление
обрабатывает :func:`handle`.  Фразы вроде «мне грустно» не перехватываются.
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

log = logging.getLogger("mood")

MOOD_PATH = ROOT / "config" / "mood.json"
MIN_VALUE = 1
MAX_VALUE = 10
MAX_WORD = 40
WEEK_DAYS = 7
PathLike = str | os.PathLike | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")
_HANDLE_LOCK = threading.RLock()

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)

_VALUE_LABELS = {
    1: "ужасное", 2: "тяжёлое", 3: "плохое", 4: "так себе", 5: "среднее",
    6: "нормальное", 7: "хорошее", 8: "хорошее", 9: "отличное", 10: "отличное",
}

_MOOD_WORDS: dict[str, int] = {
    # 10 — отличное/прекрасное/супер/счастливое
    "отличное": 10, "прекрасное": 10, "супер": 10, "счастливое": 10,
    "великолепное": 10, "замечательное": 10, "восхитительное": 10,
    "чудесное": 10, "шикарное": 10, "классное": 10, "отлично": 10,
    "прекрасно": 10, "великолепно": 10, "замечательно": 10, "восхитительно": 10,
    "кайф": 10, "восторг": 10, "на высоте": 10,
    # 8 — хорошее/радостное
    "хорошее": 8, "радостное": 8, "хорошо": 8, "радостно": 8,
    "позитивное": 8, "приятное": 8, "бодрое": 8, "теплое": 8, "светлое": 8,
    # 6 — нормальное/обычное/спокойное
    "нормальное": 6, "обычное": 6, "спокойное": 6, "нормально": 6,
    "обычно": 6, "спокойно": 6, "ровное": 6, "устойчивое": 6,
    # 5 — так себе/среднее
    "так себе": 5, "среднее": 5, "средне": 5, "терпимое": 5,
    "ничего особенного": 5, "более менее": 5, "удовлетворительное": 5,
    # 3 — плохое/грустное
    "плохое": 3, "грустное": 3, "плохо": 3, "грустно": 3, "печальное": 3,
    "печально": 3, "унылое": 3, "уныло": 3, "тяжелое": 3, "расстроенное": 3,
    "неважное": 3, "скверное": 3,
    # 1 — ужасное
    "ужасное": 1, "ужасно": 1, "отвратительное": 1, "отвратительно": 1,
    "кошмарное": 1, "кошмар": 1, "паршивое": 1, "хуже некуда": 1,
}

_FILLERS = frozenset({
    "у", "меня", "мне", "сегодня", "сейчас", "очень", "просто", "прямо",
    "такое", "такой", "такая", "такие", "вот", "же", "ка", "немного",
    "слегка", "свое", "моя", "мое", "мои", "сегодняшнее", "утреннее",
    "вечернее", "запиши", "запишите", "поставь", "поставьте", "отметь",
    "отметьте", "сохрани", "сохраните", "зафиксируй", "зафиксируйте",
    "напиши", "напишите", "оцени", "оценка", "поставь-ка",
})

_NUMERIC_RE = re.compile(
    r"^(?:(?:на|равно)\s+)?(?P<num>[+-]?\d{1,3})"
    r"(?:\s*(?:(?:из|/)\s*10(?:\s*балл(?:а|ов)?)?|балл(?:а|ов)?))?$"
)

_QUERY_TRIGGERS = frozenset({
    "как мое настроение", "как мое настроение сегодня", "как мое настроение сейчас",
    "как у меня настроение", "как у меня настроение сегодня", "как настроение",
    "как настроение сегодня", "как настроение сейчас",
    "какое у меня настроение", "какое у меня настроение сегодня",
    "какое у меня сегодня настроение", "какое сейчас настроение",
    "какое настроение", "какое настроение сегодня", "какое настроение у меня",
    "какое настроение у меня сегодня", "покажи мое настроение",
    "покажи настроение", "узнай мое настроение", "настроение сегодня",
    "мое настроение", "мое настроение сегодня", "что с моим настроением",
})
_QUERY_RE = re.compile(
    r"^(?:как|какое|какая)\b(?=.*\b(?:мое|у меня|сегодня|сейчас)\b).*\bнастроени[ея]\b"
)
_WEEK_TRIGGERS = frozenset({
    "настроение за неделю", "статистика настроения",
    "статистика настроения за неделю", "настроение за последние 7 дней",
    "настроение за 7 дней", "как настроение за неделю",
    "какое настроение было за неделю", "покажи статистику настроения",
    "покажи настроение за неделю", "сводка настроения", "итоги настроения",
    "настроение за последнюю неделю",
})
_WEEK_RE = re.compile(
    r"^(?:(?:статистика|сводка|итоги)\b.*\bнастроени"
    r"|настроени\w*\s+за\s+(?:последн\w+\s+)?(?:неделю|7\s+дней))"
)
_DELETE_TODAY_TRIGGERS = frozenset({
    "удали настроение", "удали запись настроения", "удали настроение за сегодня",
    "удали сегодняшнее настроение", "удали мое настроение", "удали мою запись настроения",
    "удали запись настроения за сегодня",
})
_CLEAR_TRIGGERS = frozenset({
    "очисти настроение", "очисти статистику настроения", "очисти всю статистику настроения",
    "удали все записи настроения", "удали всю статистику настроения",
    "удали все настроения", "удали всю историю настроения",
})
_QUERY_PREFIXES = frozenset({"скажи", "подскажи", "покажи", "расскажи", "напомни", "узнай"})


class MoodError(ValueError):
    """Ошибка команды настроения (с понятным пользователю текстом)."""


# ------------------------------------------------------------------ helpers
def _clean_word(value: Any) -> str:
    text = _CTRL_RE.sub(" ", str(value or ""))
    return _SPACE_RE.sub(" ", text).strip()[:MAX_WORD]


def _coerce_value(value: Any) -> int:
    if isinstance(value, bool):
        raise MoodError("Настроение должно быть целым числом от 1 до 10.")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        number = int(value.strip())
    else:
        raise MoodError("Настроение должно быть целым числом от 1 до 10.")
    if not MIN_VALUE <= number <= MAX_VALUE:
        raise MoodError("Настроение измеряется по шкале от 1 до 10.")
    return number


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
    raise MoodError("Дата должна быть в формате ГГГГ-ММ-ДД.")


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


def value_label(value: Any) -> str:
    """Человекочитаемая подпись для значения 1..10."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "настроение"
    return _VALUE_LABELS.get(max(MIN_VALUE, min(MAX_VALUE, number)), "настроение")


def _date_ru(key: Any) -> str:
    try:
        parsed = date.fromisoformat(str(key)[:10])
        return f"{parsed.day} {_MONTHS_GEN[parsed.month - 1]}"
    except (TypeError, ValueError):
        return str(key or "")


def week_comment(average: float | None) -> str:
    """Короткий бережный комментарий к среднему за неделю."""
    if average is None:
        return ""
    if average >= 8.5:
        return "Кажется, неделя была светлой — здорово, что есть такие дни."
    if average >= 7:
        return "В целом неделя получилась доброй."
    if average >= 5.5:
        return "Неделя была ровной, с подъёмами и спадами."
    if average >= 4:
        return "Неделя выдалась не самой простой — пусть будет больше мягких минут."
    return "Неделя была тяжёлой. Мне жаль, что так; я рядом."


# -------------------------------------------------------------------- store
class MoodStore:
    """JSON-хранилище настроения: одна запись на дату, атомарная запись.

    ``path=None`` означает использовать текущее значение модульной константы
    :data:`MOOD_PATH` (поэтому monkeypatch работает и после создания store).
    ``now_fn`` может возвращать ``datetime``, ``date`` или timestamp (float).
    """

    def __init__(self, path: PathLike = None, now_fn: Callable[[], Any] | None = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now_fn = now_fn
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(MOOD_PATH)

    def _now(self) -> datetime:
        if self._now_fn is None:
            return datetime.now()
        try:
            return _coerce_moment(self._now_fn())
        except Exception:  # noqa: BLE001 — сломанные часы не должны ронять store
            return datetime.now()

    def _read_locked(self) -> list[dict[str, Any]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError:
            return []
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return []
        items = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return []
        by_date: dict[str, dict[str, Any]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                day = _date_key(item.get("date"))
                value = _coerce_value(item.get("value"))
            except MoodError:
                continue
            word = _clean_word(item.get("word"))
            try:
                ts = float(item.get("ts") or 0.0)
            except (TypeError, ValueError):
                ts = 0.0
            if not math.isfinite(ts):
                ts = 0.0
            by_date[day] = {"date": day, "value": value, "word": word, "ts": ts}
        return [by_date[day] for day in sorted(by_date)]

    def _write_locked(self, entries: list[dict[str, Any]]) -> None:
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"entries": entries}, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    # --------------------------------------------------------------- reads
    def load(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self._read_locked()]

    def entries(self) -> list[dict[str, Any]]:
        return self.load()

    def all(self) -> list[dict[str, Any]]:
        return self.load()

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

    # -------------------------------------------------------------- writes
    def set(self, day: Any, value: Any, word: Any = "") -> dict[str, Any]:
        """Записать/заменить настроение на дату ``day`` (одна запись на дату)."""
        with self._lock:
            key = _date_key(day)
            number = _coerce_value(value)
            clean_word = _clean_word(word)
            now = self._now()
            entry = {"date": key, "value": number, "word": clean_word, "ts": now.timestamp()}
            entries = [e for e in self._read_locked() if e["date"] != key]
            entries.append(entry)
            entries.sort(key=lambda e: e["date"])
            self._write_locked(entries)
            return dict(entry)

    def put(self, day: Any, value: Any, word: Any = "") -> dict[str, Any]:
        return self.set(day, value, word)

    def add(self, day: Any, value: Any, word: Any = "") -> dict[str, Any]:
        return self.set(day, value, word)

    def record(self, value: Any, word: Any = "", *, date: Any = None) -> dict[str, Any]:
        """Записать настроение на указанную дату или на сегодня (по ``now_fn``)."""
        day = self._now().date().isoformat() if date is None else _date_key(date)
        return self.set(day, value, word)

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

    # --------------------------------------------------------------- stats
    def week_stats(self, days: int = WEEK_DAYS) -> dict[str, Any]:
        """Статистика за последние ``days`` календарных дат (включая сегодня)."""
        try:
            span = max(1, min(int(days), 366))
        except (TypeError, ValueError):
            span = WEEK_DAYS
        with self._lock:
            today = self._now().date()
            start = today - timedelta(days=span - 1)
            entries = self._read_locked()
            window: list[dict[str, Any]] = []
            for entry in entries:
                try:
                    day = date.fromisoformat(entry["date"])
                except (TypeError, ValueError):
                    continue
                if start <= day <= today:
                    window.append(entry)
            values = [entry["value"] for entry in window]
            average = round(sum(values) / len(values), 2) if values else None
            last = entries[-1] if entries else None
            return {
                "days": span,
                "start": start.isoformat(),
                "end": today.isoformat(),
                "count": len(window),
                "average": average,
                "last": dict(last) if last is not None else None,
                "comment": week_comment(average),
                "entries": [dict(e) for e in window],
            }


# ------------------------------------------------------------------ parsing
def _clean_cmd(text: Any) -> str:
    raw = str(text or "").casefold().replace("ё", "е")
    raw = re.sub(r"(?<!\w)-(\d)", r" минус \1", raw)
    raw = raw.replace("/", " из ")
    raw = re.sub(r"[^a-zа-я0-9]+", " ", raw)
    raw = _POLITE_RE.sub(" ", raw)
    return " ".join(raw.split())


def _strip_fillers(tokens: list[str]) -> list[str]:
    start, end = 0, len(tokens)
    while start < end and tokens[start] in _FILLERS:
        start += 1
    while end > start and tokens[end - 1] in _FILLERS:
        end -= 1
    return tokens[start:end]


def _strip_query_prefix(cmd: str) -> str:
    tokens = cmd.split()
    while tokens and tokens[0] in _QUERY_PREFIXES:
        tokens = tokens[1:]
    return " ".join(tokens)


def _interpret_expr(expr: str) -> tuple[int, str] | None:
    s = " ".join(expr.split())
    if s.startswith("минус "):
        s = "-" + s[len("минус "):].strip()
    match = _NUMERIC_RE.match(s)
    if match:
        number = int(match.group("num"))
        if not MIN_VALUE <= number <= MAX_VALUE:
            raise MoodError("Настроение измеряется по шкале от 1 до 10.")
        return number, ""
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", s):
        raise MoodError("Настроение — целое число от 1 до 10.")
    if s in _MOOD_WORDS:
        return _MOOD_WORDS[s], s
    return None


def _parse_record_cmd(cmd: str) -> tuple[int, str] | None:
    tokens = cmd.split()
    try:
        index = tokens.index("настроение")
    except ValueError:
        return None
    prefix = _strip_fillers(tokens[:index])
    suffix = _strip_fillers(tokens[index + 1:])
    for candidate in (suffix, prefix):
        if not candidate:
            continue
        result = _interpret_expr(" ".join(candidate))
        if result is not None:
            return result
    return None


def parse_record(text: Any) -> tuple[int, str] | None:
    """Разобрать команду записи → ``(значение, слово)`` или ``None``.

    Для чисел вне шкалы 1..10 поднимает :class:`MoodError` с понятным текстом.
    """
    if not isinstance(text, str):
        return None
    return _parse_record_cmd(_clean_cmd(text))


# ---------------------------------------------------------------- replies
def _record_reply(entry: dict[str, Any]) -> str:
    value = entry["value"]
    word = entry.get("word") or value_label(value)
    return f"Записала: настроение {value} из 10 — {word}. {_support_for(value)}"


def _support_for(value: int) -> str:
    if value >= 9:
        return "Как здорово! Пусть этот светлый день останется с тобой подольше."
    if value >= 7:
        return "Здорово, что день сложился так тепло."
    if value == 6:
        return "Ровный день — тоже хороший. Спасибо, что замечаешь своё состояние."
    if value == 5:
        return "Пусть это состояние будет бережным к тебе, а день — чуть мягче."
    if value == 4:
        return "Бывает и так. Спасибо, что честно записываешь; я рядом."
    if value == 3:
        return "Мне жаль, что сегодня так. Я рядом — без советов и спешки."
    return "Мне очень жаль, что сейчас так тяжело. Я рядом, и пусть хоть немного тепла придёт уже сегодня."


def _display_entry(entry: dict[str, Any]) -> str:
    word = entry.get("word") or value_label(entry["value"])
    return f"{entry['value']} из 10 ({word})"


def _today_reply(store: MoodStore) -> str:
    entry = store.today()
    if entry is None:
        return "Ты ещё не записывал(а) настроение сегодня."
    return f"Твоё настроение на сегодня: {_display_entry(entry)}."


def _week_reply(store: MoodStore) -> str:
    stats = store.week_stats()
    count = stats["count"]
    last = stats["last"]
    average = stats["average"]
    if count == 0 or average is None:
        reply = "Настроение за неделю: записей 0, среднего пока нет."
        if last is not None:
            reply += f" Последняя запись: {_display_entry(last)}, {_date_ru(last['date'])}."
        return reply + " Когда захочешь, просто скажи: «моё настроение 7»."
    reply = (
        f"Настроение за неделю: записей {count}, среднее {average:.1f}. "
        f"Последняя запись: {_display_entry(last)}, {_date_ru(last['date'])}."
    )
    comment = stats.get("comment") or week_comment(average)
    if comment:
        reply += f" {comment}"
    return reply


# ------------------------------------------------------------------- handle
def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать команду настроения; ``None`` — фраза не наша."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        cmd = _clean_cmd(text)
        if not cmd:
            return None
        bare = _strip_query_prefix(cmd)
        now_value = None if now is None else _coerce_moment(now)
        store = MoodStore(now_fn=(lambda: now_value) if now_value is not None else None)
        with _HANDLE_LOCK:
            if bare in _QUERY_TRIGGERS or _QUERY_RE.match(bare):
                return _today_reply(store)
            if (
                cmd in _WEEK_TRIGGERS or bare in _WEEK_TRIGGERS
                or _WEEK_RE.match(cmd) or _WEEK_RE.match(bare)
            ):
                return _week_reply(store)
            if cmd in _CLEAR_TRIGGERS:
                removed = store.clear()
                return "Все записи настроения удалены." if removed else "Записей настроения и так нет."
            if cmd in _DELETE_TODAY_TRIGGERS:
                removed = store.delete(None)
                return "Запись настроения за сегодня удалена." if removed else "За сегодня записи настроения нет."

            parsed = _parse_record_cmd(cmd)
            if parsed is None:
                return None
            value, word = parsed
            entry = store.record(value, word)
            return _record_reply(entry)
    except MoodError as exc:
        return str(exc) or "Не получилось разобрать настроение."
    except OSError:
        return "Не получилось сохранить настроение. Попробуй ещё раз чуть позже."
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("mood handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "MoodError", "MoodStore", "MOOD_PATH", "MIN_VALUE", "MAX_VALUE", "WEEK_DAYS",
    "value_label", "week_comment", "parse_record", "handle",
]
