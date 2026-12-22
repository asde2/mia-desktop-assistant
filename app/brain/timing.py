"""Мия 3.1: время и ритуалы — секундомер, помодоро-фокус, кухня и дыхание.

Четыре маленьких навыка, которые делают Мию полезной в течение дня:

* **Секундомер** — «запусти секундомер», «сколько прошло», «останови
  секундомер», «сбрось секундомер». Умеет ставиться на паузу и продолжаться.
* **Помодоро-фокус** — «начни помодоро», «запусти фокус на 25 минут»,
  «статус помодоро», «сколько осталось фокуса», «заверши помодоро»,
  «статистика фокуса». Активная сессия и история лежат в ``config/focus.json``;
  на конец фокуса ставится обычное напоминание ``tools.call("timer", ...)``.
* **Кухонные таймеры** — пресеты для яиц, пасты, чая и кофе: «свари яйцо
  всмятку», «таймер на пасту», «завари чай», «кофе».
* **Дыхательная минутка** — «подыши со мной», «дыхательная пауза»,
  «помоги успокоиться», «дыхание квадратом». Тёплая текстовая инструкция
  без таймера и без медицинских обещаний.

Единая точка входа — :func:`handle`::

    handle("начни помодоро", now=datetime(2026, 12, 21, 14, 0))
    # 'Фокус на 25 минут запущен. Закончится в 14:35. Ты справишься!'

``handle`` возвращает готовый короткий русский ответ или ``None``, если фраза
не наша, и никогда не бросает исключения. Время для тестов передаётся через
``now`` (naive local datetime); без него используется ``datetime.now()``.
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

log = logging.getLogger("timing")

FOCUS_PATH = ROOT / "config" / "focus.json"

MAX_HISTORY = 200
DEFAULT_FOCUS_MINUTES = 25
MIN_FOCUS_MINUTES = 1
MAX_FOCUS_MINUTES = 180
FOCUS_TIMER_LABEL = "Помодоро завершён — сделай паузу"

__all__ = [
    "handle",
    "Stopwatch",
    "STOPWATCH",
    "FocusStore",
    "FocusError",
    "FOCUS_PATH",
    "KITCHEN_PRESETS",
    "BREATHING_PATTERNS",
    "format_duration",
]


# ------------------------------------------------------------------ общее
_WS_RE = re.compile(r"\s+")
_WAKE_RE = re.compile(r"^(?:мия|миа|кити|мия тян|дипсик)\s+")
_POLITE_RE = re.compile(r"(?:^|\s)(?:пожалуйста|пожалста|пж|плз)(?=\s|$)")
_LEAD_FILLER_RE = re.compile(r"^(?:ну|а|и|давай|давай ка|давай-ка)\s+")
_NON_TEXT_RE = re.compile(r"[^\w\s+\-:/]")


def _normalize(text: Any) -> str:
    """Привести живую фразу к нижнему регистру и убрать лишние знаки."""
    if not isinstance(text, str):
        return ""
    value = text.casefold().replace("ё", "е")
    for dash in ("−", "–", "—", "―"):
        value = value.replace(dash, "-")
    value = value.replace("_", " ")
    value = _NON_TEXT_RE.sub(" ", value)
    value = _WS_RE.sub(" ", value).strip()
    value = _WAKE_RE.sub("", value)
    value = _POLITE_RE.sub(" ", value)
    value = _WS_RE.sub(" ", value).strip()
    for _ in range(3):
        cleaned = _LEAD_FILLER_RE.sub("", value)
        if cleaned == value:
            break
        value = cleaned
    return value.strip()


def _as_dt(value: Any = None) -> datetime:
    """Привести ``now`` к naive local datetime; None — текущее время."""
    if value is None:
        return datetime.now()
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            moment = datetime.fromtimestamp(float(value))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    else:
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return datetime.now()
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment


def _plural_ru(value: float | int, forms: tuple[str, str, str]) -> str:
    """Русская форма для числа: (1, 2–4, 5+/0); дробное → форма «2–4»."""
    number = abs(float(value))
    rounded = round(number)
    if abs(number - rounded) > 1e-9:
        return forms[1]
    count = int(rounded)
    if count % 100 in (11, 12, 13, 14):
        return forms[2]
    last = count % 10
    if last == 1:
        return forms[0]
    if last in (2, 3, 4):
        return forms[1]
    return forms[2]


def format_duration(seconds: float | int) -> str:
    """Секунды → короткая русская запись: «1 мин 23 с», «2 мин 05 с», «1 ч 02 мин 05 с»."""
    try:
        total = int(math.floor(max(0.0, float(seconds))))
    except (TypeError, ValueError):
        total = 0
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} ч {minutes:02d} мин {secs:02d} с"
    if minutes:
        return f"{minutes} мин {secs:02d} с"
    return f"{secs} с"


def _human_span(seconds: float | int) -> str:
    """Для фокуса: целые минуты — словами («25 минут»), иначе как секундомер."""
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        total = 0
    if total >= 60 and total % 60 == 0:
        minutes = total // 60
        return f"{minutes} {_plural_ru(minutes, ('минута', 'минуты', 'минут'))}"
    return format_duration(total)


def _call_timer(minutes: float, label: str) -> Any:
    """Единственный разрешённый способ поставить напоминание."""
    from . import tools  # ленивый импорт: тесты подменяют tools.call

    return tools.call("timer", {"minutes": float(minutes), "label": label})


def _short_number(value: float, digits: int = 1) -> str:
    """Число без хвостовых нулей: 40.0 → «40», 35.5 → «35.5»."""
    try:
        text = f"{round(float(value), digits):.{digits}f}"
    except (TypeError, ValueError):
        return "0"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


# ------------------------------------------------------------------ секундомер
class Stopwatch:
    """Секундомер с паузой и продолжением.

    ``now_fn`` — источник времени (для тестов); методы принимают необязательный
    ``now``, чтобы :func:`handle` мог передать детерминированное время.
    ``elapsed()`` возвращает секунды (float), ``status()`` — ``'running'``,
    ``'stopped'`` или ``'idle'``.
    """

    def __init__(self, now_fn: Callable[[], datetime] | None = None) -> None:
        self._now_fn = now_fn or datetime.now
        self._running = False
        self._stopped = False
        self._started_at: datetime | None = None
        self._accumulated = 0.0

    def _moment(self, now: datetime | None = None) -> datetime:
        if now is not None:
            return _as_dt(now)
        return _as_dt(self._now_fn())

    def start(self, now: datetime | None = None) -> bool:
        """Запустить (или продолжить после паузы). True — если запустили сейчас."""
        if self._running:
            return False
        self._started_at = self._moment(now)
        self._running = True
        self._stopped = False
        return True

    def stop(self, now: datetime | None = None) -> bool:
        """Остановить с сохранением накопленного времени. True — если шёл."""
        if not self._running:
            return False
        moment = self._moment(now)
        if self._started_at is not None:
            self._accumulated += max(0.0, (moment - self._started_at).total_seconds())
        self._started_at = None
        self._running = False
        self._stopped = True
        return True

    def reset(self, now: datetime | None = None) -> None:
        """Сбросить всё в ноль и остановить."""
        self._running = False
        self._stopped = False
        self._started_at = None
        self._accumulated = 0.0

    def elapsed(self, now: datetime | None = None) -> float:
        """Сколько секунд прошло (с учётом пауз)."""
        total = self._accumulated
        if self._running and self._started_at is not None:
            total += max(0.0, (self._moment(now) - self._started_at).total_seconds())
        return max(0.0, float(total))

    def status(self, now: datetime | None = None) -> str:
        """'running' | 'stopped' | 'idle'."""
        if self._running:
            return "running"
        if self._stopped:
            return "stopped"
        return "idle"


STOPWATCH = Stopwatch()

_STOPWATCH_START_STEMS = (
    "запуст", "запуск", "включ", "старт", "начн", "начина",
    "засек", "поехали", "погнали", "жми",
)
_STOPWATCH_STOP_STEMS = ("останов", "останавлива", "выключ", "стоп", "прекрат", "хватит", "пауз")
_STOPWATCH_RESET_STEMS = ("сброс", "обнул", "очист")
_STOPWATCH_QUERY_PHRASES = frozenset({
    "сколько прошло",
    "сколько прошло времени",
    "сколько уже прошло",
    "сколько прошло уже",
    "сколько натикало",
    "сколько набежало",
    "сколько прошло на секундомере",
    "сколько прошло по секундомеру",
})


def _has_stem(norm: str, stems: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?:^|\s){re.escape(stem)}\w*", norm) for stem in stems)


def _stopwatch_report(moment: datetime) -> str:
    elapsed_sec = STOPWATCH.elapsed(now=moment)
    status = STOPWATCH.status(now=moment)
    if status == "running":
        return f"Прошло {format_duration(elapsed_sec)}."
    if status == "stopped":
        return f"На секундомере {format_duration(elapsed_sec)} — остановлен."
    return "Секундомер не запущен."


def _handle_stopwatch(norm: str, moment: datetime) -> str | None:
    if "секундомер" not in norm:
        if norm in _STOPWATCH_QUERY_PHRASES:
            return _stopwatch_report(moment)
        return None
    if _has_stem(norm, _STOPWATCH_RESET_STEMS):
        STOPWATCH.reset()
        return "Секундомер сброшен."
    if _has_stem(norm, _STOPWATCH_STOP_STEMS):
        was_running = STOPWATCH.stop(now=moment)
        elapsed_sec = STOPWATCH.elapsed(now=moment)
        if was_running:
            return f"Секундомер остановлен: {format_duration(elapsed_sec)}."
        if STOPWATCH.status(now=moment) == "stopped":
            return f"Секундомер уже остановлен: {format_duration(elapsed_sec)}."
        return "Секундомер ещё не запущен — скажи «запусти секундомер»."
    if _has_stem(norm, _STOPWATCH_START_STEMS):
        restart = any(word in norm for word in ("заново", "сначала", "с нуля"))
        if restart:
            STOPWATCH.reset()
        if STOPWATCH.start(now=moment):
            elapsed_sec = STOPWATCH.elapsed(now=moment)
            if restart:
                return "Секундомер запущен заново."
            if elapsed_sec > 0.0:
                return f"Секундомер запущен. Продолжаю с {format_duration(elapsed_sec)}."
            return "Секундомер запущен."
        return f"Секундомер уже идёт: прошло {format_duration(STOPWATCH.elapsed(now=moment))}."
    return _stopwatch_report(moment)


# ------------------------------------------------------------------ помодоро
class FocusError(ValueError):
    """Ошибка состояния фокуса (например, попытка начать вторую сессию)."""


_FOCUS_LOCK = threading.RLock()


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _decode_active(raw: Any) -> dict[str, Any] | None:
    """Разобрать сохранённую активную сессию; битую — игнорировать."""
    if not isinstance(raw, dict):
        return None
    try:
        started = datetime.fromisoformat(str(raw.get("started")))
        minutes = int(raw.get("duration_min"))
    except (TypeError, ValueError, OverflowError):
        return None
    if minutes < MIN_FOCUS_MINUTES or minutes > MAX_FOCUS_MINUTES:
        return None
    if started.tzinfo is not None:
        started = started.replace(tzinfo=None)
    return {
        "started": started,
        "duration_min": minutes,
        "ends": started + timedelta(minutes=minutes),
    }


class FocusStore:
    """Активная помодоро-сессия и история в ``config/focus.json``.

    Формат файла::

        {"version": 1,
         "active": {"started": "2026-12-21T14:00:00", "duration_min": 25} | null,
         "history": [{"started": ..., "ended": ..., "minutes": 25.0,
                      "seconds": 1500, "planned_minutes": 25,
                      "completed": true}, ...]}

    Запись атомарная (временный файл в той же папке + ``os.replace``), чтение
    устойчиво к битому JSON, чужим типам и мусору в истории. История
    ограничена ``MAX_HISTORY`` последними записями.
    """

    def __init__(self, path: str | os.PathLike | None = None) -> None:
        self.path = Path(path) if path is not None else Path(FOCUS_PATH)

    # ------------------------------------------------------------ файл
    def _read(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"version": 1, "active": None, "history": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return empty
        if not isinstance(data, dict):
            return empty
        raw_history = data.get("history")
        history = [item for item in raw_history if isinstance(item, dict)] if isinstance(raw_history, list) else []
        active = data.get("active") if isinstance(data.get("active"), dict) else None
        return {"version": 1, "active": active, "history": history[-MAX_HISTORY:]}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.path)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _remember(data: dict[str, Any], entry: dict[str, Any]) -> None:
        history = data.get("history")
        if not isinstance(history, list):
            history = []
            data["history"] = history
        history.append(entry)
        if len(history) > MAX_HISTORY:
            del history[: len(history) - MAX_HISTORY]

    @staticmethod
    def _make_entry(
        started: datetime,
        ended: datetime,
        seconds: float,
        planned: int,
        completed: bool,
    ) -> dict[str, Any]:
        seconds = max(0.0, float(seconds))
        return {
            "started": _iso(started),
            "ended": _iso(ended),
            "minutes": round(seconds / 60.0, 1),
            "seconds": int(round(seconds)),
            "planned_minutes": int(planned),
            "completed": bool(completed),
        }

    # ------------------------------------------------------------ чтение
    def load(self) -> dict[str, Any]:
        """Вернуть копию содержимого файла (или пустую структуру)."""
        with _FOCUS_LOCK:
            data = self._read()
            return {"version": 1, "active": data["active"], "history": [dict(e) for e in data["history"]]}

    def history(self) -> list[dict[str, Any]]:
        with _FOCUS_LOCK:
            return [dict(item) for item in self._read()["history"]]

    def active(self, now: datetime | None = None) -> dict[str, Any] | None:
        """Активная сессия с расчётами или None.

        Ключи: ``started``/``ends`` (ISO), ``duration_min``, ``remaining_sec``,
        ``elapsed_sec``.
        """
        with _FOCUS_LOCK:
            decoded = _decode_active(self._read().get("active"))
            if decoded is None:
                return None
            moment = _as_dt(now)
            return {
                "started": _iso(decoded["started"]),
                "ends": _iso(decoded["ends"]),
                "duration_min": decoded["duration_min"],
                "remaining_sec": max(0.0, (decoded["ends"] - moment).total_seconds()),
                "elapsed_sec": max(0.0, (moment - decoded["started"]).total_seconds()),
            }

    # ------------------------------------------------------------ изменения
    def settle(self, now: datetime) -> dict[str, Any] | None:
        """Закрыть истёкшую сессию как выполненную. Вернуть запись или None."""
        moment = _as_dt(now)
        with _FOCUS_LOCK:
            data = self._read()
            decoded = _decode_active(data.get("active"))
            if decoded is None or moment < decoded["ends"]:
                return None
            entry = self._make_entry(
                decoded["started"],
                decoded["ends"],
                decoded["duration_min"] * 60.0,
                decoded["duration_min"],
                True,
            )
            data["active"] = None
            self._remember(data, entry)
            self._write(data)
            return entry

    def start(self, minutes: int, now: datetime) -> dict[str, Any]:
        """Начать сессию. Если фокус уже идёт — :class:`FocusError`."""
        moment = _as_dt(now)
        value = max(MIN_FOCUS_MINUTES, min(MAX_FOCUS_MINUTES, int(minutes)))
        with _FOCUS_LOCK:
            self.settle(moment)
            data = self._read()
            if _decode_active(data.get("active")) is not None:
                raise FocusError("фокус уже идёт")
            data["active"] = {"started": _iso(moment), "duration_min": value}
            self._write(data)
            return {
                "started": _iso(moment),
                "ends": _iso(moment + timedelta(minutes=value)),
                "duration_min": value,
                "remaining_sec": float(value * 60),
                "elapsed_sec": 0.0,
            }

    def stop(self, now: datetime) -> dict[str, Any] | None:
        """Завершить сессию досрочно (completed=False) и вернуть запись.

        Если сессия уже истекла, она сначала закрывается как выполненная, а
        метод возвращает ``None``. Если активной сессии нет — тоже ``None``.
        """
        moment = _as_dt(now)
        with _FOCUS_LOCK:
            self.settle(moment)
            data = self._read()
            decoded = _decode_active(data.get("active"))
            if decoded is None:
                return None
            if moment < decoded["started"]:
                moment = decoded["started"]
            seconds = max(0.0, (moment - decoded["started"]).total_seconds())
            entry = self._make_entry(decoded["started"], moment, seconds, decoded["duration_min"], False)
            data["active"] = None
            self._remember(data, entry)
            self._write(data)
            return entry

    def stats(self, now: datetime) -> dict[str, Any]:
        """Сёссии за календарный день ``now``: {"sessions": int, "minutes": float}."""
        moment = _as_dt(now)
        with _FOCUS_LOCK:
            self.settle(moment)
            data = self._read()
            day = moment.date().isoformat()
            sessions = 0
            total = 0.0
            for entry in data["history"]:
                ended = entry.get("ended")
                if not isinstance(ended, str) or ended[:10] != day:
                    continue
                try:
                    minutes = float(entry.get("minutes") or 0.0)
                except (TypeError, ValueError):
                    continue
                sessions += 1
                total += max(0.0, minutes)
            return {"sessions": sessions, "minutes": round(total, 1)}


_FOCUS_START_STEMS_RE = re.compile(
    r"(?:^|\s)(?:начн\w*|начина\w*|запуст\w*|запуск\w*|включ\w*|старт\w*|хочу\w*|поехали|погнали|жми)\b"
)
_FOCUS_STOP_RE = re.compile(
    r"(?:^|\s)(?:заверш\w*|закончи(?:ть)?|останов\w*|останавлива\w*|прекрат\w*|стоп|хватит|надоел\w*|выйд\w*\s+из|выйти\s+из)\b"
)
_FOCUS_WINDOW_RE = re.compile(r"сфокусир|переключ|(?:^|\s)окн\w*|(?:^|\s)окошк\w*|в\s+фокусе|без\s+фокуса")
_FOCUS_BARE_START_RE = re.compile(
    r"^(?:фокус(?:-режим)?|помодоро)(?:\s+(?:на\s+)?\d{1,4}(?:\s+минут\w*)?)?$"
)


def _is_focus_stats(norm: str) -> bool:
    if "статистик" in norm:
        return True
    if "фокусир" in norm and any(word in norm for word in ("сколько", "сегодня", "как долго", "итог")):
        return True
    if ("сегодня" in norm or "за день" in norm) and any(
        word in norm for word in ("сколько", "итог", "как долго")
    ) and "осталось" not in norm:
        return True
    if ("итог" in norm or "истори" in norm) and "фокус" in norm:
        return True
    return False


def _is_focus_status(norm: str) -> bool:
    return any(
        word in norm
        for word in (
            "статус", "осталось", "остается", "идет", "как там",
            "сколько прошло", "сколько уже", "покажи фокус", "покажи помодоро",
            "закончится", "заканчивается", "до конца",
        )
    )


def _parse_focus_minutes(norm: str) -> tuple[int, bool, int]:
    """Вернуть (минуты после зажима 1–180, был ли зажим, исходное число)."""
    raw: int | None = None
    match = re.search(r"(\d{1,4})\s*(?:минут\w*|мин\b|м\b)", norm)
    if match is None:
        match = re.search(r"(?:^|\s)(?:на|по)\s+(\d{1,4})(?=\s|$)", norm)
    if match is None:
        match = re.search(r"(\d{1,4})", norm)
    if match is not None:
        try:
            raw = int(match.group(1))
        except ValueError:
            raw = None
    if raw is None:
        return DEFAULT_FOCUS_MINUTES, False, DEFAULT_FOCUS_MINUTES
    if raw < MIN_FOCUS_MINUTES:
        return MIN_FOCUS_MINUTES, True, raw
    if raw > MAX_FOCUS_MINUTES:
        return MAX_FOCUS_MINUTES, True, raw
    return raw, False, raw


def _focus_finished_text(entry: dict[str, Any]) -> str:
    seconds = entry.get("seconds")
    if seconds is None:
        try:
            seconds = float(entry.get("minutes") or 0.0) * 60.0
        except (TypeError, ValueError):
            seconds = 0.0
    return (
        f"Фокус завершён: {_human_span(seconds)}. "
        "Ты молодец — теперь можно выдохнуть и сделать паузу."
    )


def _format_focus_stats(stats: dict[str, Any], active: dict[str, Any] | None) -> str:
    count = int(stats.get("sessions") or 0)
    total = float(stats.get("minutes") or 0.0)
    if count == 0:
        return "Сегодня фокус-сессий ещё не было. Скажи «начни помодоро» — начнём!"
    sessions_word = _plural_ru(count, ("сессия", "сессии", "сессий"))
    minutes_word = _plural_ru(total, ("минута", "минуты", "минут"))
    answer = f"Сегодня у тебя {count} {sessions_word} фокуса — {_short_number(total)} {minutes_word}."
    if active is not None:
        answer += " Сейчас идёт ещё одна."
    return answer


def _handle_focus(norm: str, moment: datetime) -> str | None:
    if not ("помодоро" in norm or "фокус" in norm or "фокусир" in norm):
        return None
    if _FOCUS_WINDOW_RE.search(norm):
        return None
    store = FocusStore()
    if _is_focus_stats(norm):
        expired = store.settle(moment)
        stats = store.stats(moment)
        active = store.active(moment)
        answer = _format_focus_stats(stats, active)
        if expired is not None and stats.get("sessions") == 1:
            answer = _focus_finished_text(expired) + " " + answer
        return answer
    if _FOCUS_STOP_RE.search(norm):
        expired = store.settle(moment)
        if expired is not None:
            return _focus_finished_text(expired)
        entry = store.stop(moment)
        if entry is None:
            return "Фокус сейчас не идёт — останавливать нечего."
        return (
            f"Фокус остановлен: прошло {_human_span(entry.get('seconds', 0))}. "
            "Сессия записана в историю."
        )
    if _is_focus_status(norm):
        expired = store.settle(moment)
        if expired is not None:
            return _focus_finished_text(expired)
        active = store.active(moment)
        if active is None:
            return "Фокус сейчас не идёт. Скажи «начни помодоро», когда будешь готов."
        end = datetime.fromisoformat(active["ends"])
        remaining = max(0, int(math.ceil(active["remaining_sec"])))
        return f"Фокус идёт: осталось {format_duration(remaining)}. Закончится в {end:%H:%M}."
    if _FOCUS_START_STEMS_RE.search(norm) or _FOCUS_BARE_START_RE.match(norm):
        minutes, clamped, raw = _parse_focus_minutes(norm)
        store.settle(moment)
        active = store.active(moment)
        if active is not None:
            remaining = max(0, int(math.ceil(active["remaining_sec"])))
            return (
                f"Фокус уже идёт: осталось {format_duration(remaining)}. "
                "Скажи «заверши помодоро», если хочешь остановить."
            )
        try:
            _call_timer(float(minutes), FOCUS_TIMER_LABEL)
        except Exception as exc:  # noqa: BLE001 — handle не должен бросать
            log.warning("focus timer call failed: %s", type(exc).__name__)
            return "Не получилось поставить напоминание о конце фокуса — попробуй ещё раз."
        try:
            store.start(minutes, moment)
        except FocusError:
            return "Фокус уже идёт — скажи «заверши помодоро», если хочешь остановить."
        except OSError as exc:
            log.warning("focus state save failed: %s", type(exc).__name__)
            return "Не получилось сохранить сессию фокуса — попробуй ещё раз."
        prefix = ""
        if clamped:
            prefix = "Минимум — 1 минута. " if raw < MIN_FOCUS_MINUTES else "Максимум — 180 минут. "
        end = moment + timedelta(minutes=minutes)
        minutes_word = _plural_ru(minutes, ("минуту", "минуты", "минут"))
        return (
            f"{prefix}Фокус на {minutes} {minutes_word} запущен. "
            f"Закончится в {end:%H:%M}. Ты справишься!"
        )
    return None


# ------------------------------------------------------------------ кухня
KITCHEN_PRESETS: dict[str, dict[str, Any]] = {
    "egg_soft": {
        "minutes": 4.0,
        "label": "яйцо всмятку",
        "hint": "Опусти яйца в кипящую воду — через 4 минуты белок будет нежным, а желток жидким.",
    },
    "egg_medium": {
        "minutes": 6.0,
        "label": "яйцо в мешочек",
        "hint": "Кипящая вода и 6 минут: белок схватится, а желток останется мягким.",
    },
    "egg_hard": {
        "minutes": 9.0,
        "label": "яйцо вкрутую",
        "hint": "Опускай в кипящую воду на 9 минут — я позову, когда будут готовы.",
    },
    "egg": {
        "minutes": 7.0,
        "label": "яйцо",
        "hint": "Кипящая вода и 7 минут — золотая середина. Я позову.",
    },
    "pasta": {
        "minutes": 8.0,
        "label": "паста",
        "hint": "Соли воду, бросай пасту после закипания и помешивай — 8 минут, и можно звать к столу.",
    },
    "tea": {
        "minutes": 3.0,
        "label": "чай",
        "hint": "Залей кипятком и накрой — за 3 минуты чай раскроется.",
    },
    "coffee": {
        "minutes": 4.0,
        "label": "кофе",
        "hint": "4 минуты — и можно наливать. Я позову.",
    },
}

_KITCHEN_PREFIX_RES = (
    re.compile(
        r"^(?:поставь|поставьте|запусти|запустите|включи|включите|заведи|заведите|поставить|запустить)"
        r"\s+(?:мне\s+)?(?:таймер|будильник|напоминание)\s+(?:на|для|под)\s+(.+)$"
    ),
    re.compile(r"^(?:таймер|будильник)\s+(?:на|для|под)\s+(.+)$"),
    re.compile(
        r"^(?:свари|сварите|сварить|завари|заварите|заварить|приготовь|приготовьте|приготовить|сделай|сделайте|сделать)"
        r"\s+(?:мне\s+)?(.+)$"
    ),
)
_KITCHEN_EGG_RE = re.compile(r"яйц")
_KITCHEN_PASTA_RE = re.compile(r"(?:^|\s)(?:паст(?:а|у|ы|е|ой|ою)|макарон\w*|спагетти|вермишел\w*|лапш\w*)(?=\s|$)")
_KITCHEN_TEA_RE = re.compile(r"(?:^|\s)ча(?:й|я|ю|ем|е)(?=\s|$)")
_KITCHEN_COFFEE_RE = re.compile(r"(?:^|\s)кофе(?=\s|$)")
_AFTER_DELAY_RE = re.compile(r"через\s+(?:\d+|пару|пять|десять|полчаса|минут\w*)")
# Слова-«обёртки», которые можно оставить вокруг блюда без глагола:
# «хочу кофе с молоком», «зелёный чай», «яйцо в мешочек». «Я люблю кофе» сюда
# не попадает — это не команда.
_KITCHEN_FILLERS = frozenset({
    "хочу", "можно", "давай", "мне", "быстро", "сейчас", "на", "завтрак", "ужин", "обед",
    "зеленый", "черный", "крепкий", "сладкий", "большую", "маленькую", "чашку", "кружку",
    "тарелку", "куриное", "куриные", "куриных", "с", "молоком", "сахаром", "сливками",
    "лимоном", "без", "сахара", "в", "смятку", "мешочек", "мешочке", "вкрутую", "крутую",
})


def _strip_kitchen_prefix(norm: str) -> tuple[str, bool]:
    """Снять глагол-команду («свари …», «таймер на …»). Второй элемент — был ли он."""
    for pattern in _KITCHEN_PREFIX_RES:
        match = pattern.match(norm)
        if match is not None:
            return match.group(1).strip(), True
    return norm, False


def _bare_kitchen_ok(rest: str) -> bool:
    """Без глагола принимаем только короткую «голую» команду вроде «кофе»."""
    for token in rest.split():
        if token in _KITCHEN_FILLERS:
            continue
        if _KITCHEN_EGG_RE.search(token):
            continue
        if _KITCHEN_PASTA_RE.search(" " + token) or _KITCHEN_TEA_RE.search(" " + token) or _KITCHEN_COFFEE_RE.search(" " + token):
            continue
        return False
    return True


def _detect_kitchen_dish(rest: str) -> str | None:
    """Определить блюдо по короткой фразе; несколько блюд сразу — не наше."""
    found: list[str] = []
    if _KITCHEN_EGG_RE.search(rest):
        if "всмятку" in rest or "в смятку" in rest:
            found.append("egg_soft")
        elif "мешоч" in rest:
            found.append("egg_medium")
        elif "вкрутую" in rest or "в крутую" in rest:
            found.append("egg_hard")
        else:
            found.append("egg")
    if _KITCHEN_PASTA_RE.search(rest):
        found.append("pasta")
    if _KITCHEN_TEA_RE.search(rest):
        found.append("tea")
    if _KITCHEN_COFFEE_RE.search(rest):
        found.append("coffee")
    if len(found) != 1:
        return None
    return found[0]


def _handle_kitchen(norm: str) -> str | None:
    if "напомн" in norm or _AFTER_DELAY_RE.search(norm):
        return None  # общие напоминания «через N минут» — не наша территория
    rest, prefixed = _strip_kitchen_prefix(norm)
    if not rest or len(rest) > 80 or re.search(r"\d", rest):
        return None
    if not prefixed and not _bare_kitchen_ok(rest):
        return None
    dish = _detect_kitchen_dish(rest)
    if dish is None:
        return None
    preset = KITCHEN_PRESETS[dish]
    try:
        result = _call_timer(float(preset["minutes"]), str(preset["label"]))
    except Exception as exc:  # noqa: BLE001
        log.warning("kitchen timer call failed: %s", type(exc).__name__)
        return "Не получилось поставить таймер — попробуй ещё раз."
    result_text = str(result or "").strip()
    if not result_text:
        return "Не получилось поставить таймер — попробуй ещё раз."
    separator = "" if result_text.endswith((".", "!", "?")) else "."
    return f"{result_text}{separator} {preset['hint']}"


# ------------------------------------------------------------------ дыхание
BREATHING_PATTERNS: dict[str, dict[str, Any]] = {
    "478": {
        "title": "4–7–8",
        "inhale": 4,
        "hold": 7,
        "exhale": 8,
        "hold_after": 0,
        "rounds": 4,
    },
    "square": {
        "title": "квадратом",
        "inhale": 4,
        "hold": 4,
        "exhale": 4,
        "hold_after": 4,
        "rounds": 4,
    },
}

_BREATHING_478_TEXT = (
    "Давай подышим 4–7–8, четыре круга: вдох носом на 4 счёта, задержка на 7, "
    "выдох ртом на 8. Дыши в удобном темпе; если закружится голова — просто "
    "вернись к обычному дыханию. Я рядом."
)
_BREATHING_SQUARE_TEXT = (
    "Дыхание квадратом, четыре круга: вдох на 4 счёта, задержка на 4, выдох на 4 "
    "и снова задержка на 4. Представь, что обводишь взглядом квадрат — по одной "
    "стороне на каждый счёт. Если закружится голова — вернись к обычному дыханию. Я рядом."
)
_BREATHING_MEDICAL_RE = re.compile(
    r"недостаточн|бол(?:ит|ь|и|езн|ят)|врач|кашел|кашель|одышк|температур|диагноз|"
    r"аллерг|астм|сердц|тахикард|давлен|лекарств|таблетк|беременн|тяжело\s+дыш|"
    r"сколько\s+стоит|купить|стоимость|цен[аы]"
)
_FOUR_FOUR_RE = re.compile(r"(?:^|\s)4[\s-]+4[\s-]+4[\s-]+4(?=\s|$)")
_FOUR_SEVEN_EIGHT_RE = re.compile(r"(?:^|\s)4[\s-]+7[\s-]+8(?=\s|$)")


def _handle_breathing(norm: str) -> str | None:
    if _BREATHING_MEDICAL_RE.search(norm):
        return None
    four_four = bool(_FOUR_FOUR_RE.search(norm))
    four_seven_eight = bool(_FOUR_SEVEN_EIGHT_RE.search(norm))
    square = (
        ("квадрат" in norm and ("дыха" in norm or "подыш" in norm or len(norm) <= 16))
        or (four_four and (len(norm) <= 16 or "дыха" in norm or "подыш" in norm or "квадрат" in norm))
    )
    if square:
        return _BREATHING_SQUARE_TEXT
    breathing = (
        "подыш" in norm
        or "дыхательн" in norm
        or "дыхание" in norm
        or "дыхания" in norm
        or (four_seven_eight and len(norm) <= 16)
        or any(
            phrase in norm
            for phrase in (
                "помоги успоко",
                "помочь успоко",
                "успокой меня",
                "помоги расслабить",
                "нужно успоко",
                "хочу успоко",
                "мне успоко",
                "давай успоко",
            )
        )
    )
    if breathing:
        return _BREATHING_478_TEXT
    return None


# ------------------------------------------------------------------ вход
def handle(text: str, *, now: datetime | None = None, cfg=None) -> str | None:
    """Обработать фразу про время и ритуалы Мии.

    Возвращает готовый короткий ответ или ``None``, если фраза не наша.
    Никогда не бросает исключений. ``now`` — naive local datetime для тестов
    и детерминизма; ``cfg`` принимается по общему контракту мини-модулей.
    """
    del cfg  # общий контракт; настроек, влияющих на эти навыки, пока нет
    try:
        norm = _normalize(text)
        if not norm:
            return None
        moment = _as_dt(now)
        for part in (_handle_stopwatch, _handle_focus):
            answer = part(norm, moment)
            if answer is not None:
                return answer
        answer = _handle_kitchen(norm)
        if answer is not None:
            return answer
        answer = _handle_breathing(norm)
        if answer is not None:
            return answer
        return None
    except Exception as exc:  # noqa: BLE001 — handle не должен бросать
        log.warning("timing handler failed: %s", type(exc).__name__)
        return None
