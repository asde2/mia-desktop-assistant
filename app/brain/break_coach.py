"""Мия 3.5: мягкие напоминания о паузе.

Локальный (stdlib, без сети и без блокирующих вызовов) помощник, который
замечает, что человек долго сидит за компьютером, и предлагает маленькую
паузу — без чувства вины, приказов и медицины.

Публичный API
-------------
* ``BREAK_STATE_PATH`` — ``config/break_state.json`` (атомарная запись:
  mkstemp + fsync + os.replace, RLock, терпимость к битому JSON).
* ``idle_seconds(now=None) -> float | None`` — реальное время бездействия
  пользователя в Windows через ``GetLastInputInfo`` + ``GetTickCount``.
  При ошибке / не-Windows / исключении — ``None``. Никакого ввода не делает.
* ``BreakCoach(state_path=None, clock=None, idle_fn=None)`` — класс с
  внедряемыми зависимостями; ``clock`` — вызываемый объект без аргументов,
  возвращающий секунды Unix-эпохи (``None`` → ``time.time`` в момент вызова),
  ``idle_fn`` — вызываемый объект без аргументов, возвращающий секунды
  бездействия (или число). ``now`` в ``tick``/``handle`` — число (epoch),
  ``datetime``, ``date`` или ``None``; при переданном ``now`` всё
  детерминированно (кроме настоящего idle, если его не подменили).
* ``tick(*, now=None, idle_fn=None, cfg=None) -> dict | None`` —
  ``{"kind": "break", "text": ..., "active_minutes": N, "idle_seconds": X}``
  или ``None``. Если человек бездействовал ≥ ``break_idle_reset_seconds``
  (по умолчанию 300 с) — считаем, что он отдохнул: ``active_seconds``
  сбрасывается. Если idle недоступен (``None``/ошибка/не-Windows) — не
  отключаемся: ведём активное время по дельте между тиками (fallback), но
  большой разрыв (> ``break_idle_reset_seconds``) считаем паузой и
  сбрасываем цикл. При активном использовании к ``active_seconds``
  добавляется дельта между тиками, но не больше ``MAX_TICK_DELTA_SECONDS``
  (180 с) — чтобы после сна или долгого отсутствия не «прыгать». День
  меняется — счётчики дня сбрасываются. Напоминание: ``active_seconds >=
  break_after_minutes * 60`` (по умолчанию 45 мин; или
  ``interval_override_minutes`` из state), прошло ≥
  ``break_cooldown_minutes * 60`` (по умолчанию 5 мин) с последнего
  напоминания и сегодня напоминаний меньше ``break_max_per_day``
  (по умолчанию 100 — практического дневного лимита нет). Ночью (23:00–06:59)
  напоминания НЕ блокируются: если человек реально активен и засиделся,
  тон просто спокойнее и короче. После напоминания ``active_seconds``
  сбрасывается (новый цикл), обновляются ``last_reminder_ts``, счётчики дня
  и ``total_reminders``, состояние сохраняется.
* ``handle(text, *, now=None, cfg=None, idle_fn=None) -> str | None`` —
  локальные команды: «как долго я сижу?», «я встал», «выключи/включи
  напоминания о паузе», «напоминай про паузу каждые 40 минут» и т.п.
  Чужие фразы (разминка глаз/шеи, «как долго я сплю?», «я устал», таймеры)
  возвращают ``None``; текст пользователя не логируется и не хранится.

Настройки читаются через ``getattr``/``dict.get`` из ``cfg``:
``break_reminders_enabled`` (True), ``break_after_minutes`` (45),
``break_cooldown_minutes`` (5), ``break_idle_reset_seconds`` (300),
``break_max_per_day`` (100). Пользовательский override интервала (10..240 мин)
хранится в state как ``interval_override_minutes`` и имеет приоритет над
``break_after_minutes``.

Состояние (без текста пользователя): ``day``, ``active_seconds`` (текущий
цикл без паузы), ``active_today_seconds`` (всего сегодня), ``last_tick_ts``,
``last_reminder_ts``, ``last_break_ts``, ``reminders_today``,
``reminders_by_day`` (≤7 дат), ``total_reminders``, ``enabled`` (override
пользователя, по умолчанию True), ``interval_override_minutes`` (или None).

Честные ограничения: точный idle доступен только в Windows; напоминания
работают, только пока запущен Pipeline (его цикл вызывает ``tick``) — после
интеграции root. Без доступа к idle модуль продолжает вести активное время
по дельте тиков (большой разрыв = пауза), а не отключается.
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import re
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("break_coach")

BREAK_STATE_PATH = ROOT / "config" / "break_state.json"

PathLike = str | os.PathLike | None
NowLike = Any

MAX_TICK_DELTA_SECONDS = 180.0
MAX_REMINDER_HISTORY_DAYS = 7
MIN_INTERVAL_MINUTES = 10
MAX_INTERVAL_MINUTES = 240
QUIET_START_HOUR = 23
QUIET_END_HOUR = 7

DEFAULT_BREAK_AFTER_MINUTES = 45
DEFAULT_BREAK_COOLDOWN_MINUTES = 5
DEFAULT_BREAK_IDLE_RESET_SECONDS = 300
DEFAULT_BREAK_MAX_PER_DAY = 100

STATE_VERSION = 1

REMINDER_TEXTS: dict[str, str] = {
    "short": (
        "Ты уже около часа за компьютером — может, встанешь, разомнёшь плечи "
        "и попьёшь воды? Я подожду."
    ),
    "long": (
        "Ты за компьютером уже больше часа. Ты многое успел(а) — сделай "
        "маленькую паузу: разомнись, попей воды, а я подожду."
    ),
    "very_long": (
        "Ты за компьютером уже больше полутора часов. Ты правда много "
        "сделал(а) — самое время на короткую паузу: встань, разомнись и "
        "попей воды, а я подожду."
    ),
    "night": (
        "Уже поздно, а ты всё за компьютером. Может, короткая пауза — "
        "размяться и попить воды?"
    ),
}

BREAK_ACK_REPLY = "Отлично! Пауза засчитана — начну считать заново, когда снова сядешь."
NO_DATA_REPLY = "Пока я не успела засечь, сколько ты за компьютером."
DISABLED_REPLY = "Хорошо, напоминания о паузе выключены."
ENABLED_REPLY = "Включила: буду мягко напоминать, если засидишься."

_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")
_LEADING_FILLERS = frozenset({"а", "ну", "скажи", "подскажи", "мия", "слушай"})


# --------------------------------------------------------------------------- #
# маленькие помощники
# --------------------------------------------------------------------------- #
def _as_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_seconds(value: Any) -> float:
    number = _as_number(value)
    if number is None or number < 0:
        return 0.0
    return number


def _cfg_get(cfg: Any, name: str, default: Any) -> Any:
    if cfg is None:
        return default
    if isinstance(cfg, dict):
        value = cfg.get(name, default)
    else:
        value = getattr(cfg, name, default)
    return default if value is None else value


def _cfg_bool(cfg: Any, name: str, default: bool) -> bool:
    value = _cfg_get(cfg, name, default)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "нет", "")
    return bool(value)


def _cfg_minutes(cfg: Any, name: str, default: float, *, minimum: float = 0.0, maximum: float | None = None) -> float:
    number = _as_number(_cfg_get(cfg, name, default))
    if number is None:
        number = float(default)
    if number < minimum:
        number = float(default) if default >= minimum else minimum
    if maximum is not None and number > maximum:
        number = maximum
    return float(number)


def _now_ts(now: NowLike, clock: Callable[[], float] | None) -> float:
    """Привести now к секундам Unix-эпохи (или взять часы)."""
    if now is not None:
        if isinstance(now, datetime):
            try:
                return float(now.timestamp())
            except (OverflowError, OSError, ValueError):
                pass
        elif isinstance(now, date):
            try:
                return float(datetime(now.year, now.month, now.day).timestamp())
            except (OverflowError, OSError, ValueError):
                pass
        elif isinstance(now, str):
            try:
                return float(datetime.fromisoformat(now.strip()).timestamp())
            except (ValueError, OverflowError, OSError):
                pass
        elif not isinstance(now, bool):
            number = _as_number(now)
            if number is not None:
                return number
    try:
        value = clock() if clock is not None else time.time()
        number = _as_number(value)
        if number is not None:
            return number
    except Exception as exc:  # noqa: BLE001
        log.debug("break_coach: clock failed (%s)", type(exc).__name__)
    return time.time()


def _day_key(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return date.today().isoformat()


def _plural_ru(number: int, one: str, few: str, many: str) -> str:
    value = abs(int(number))
    if value % 100 in (11, 12, 13, 14):
        return many
    last = value % 10
    if last == 1:
        return one
    if last in (2, 3, 4):
        return few
    return many


def format_duration(seconds: Any) -> str:
    """«1 ч 20 мин», «47 мин», «1 ч», «меньше минуты» или «0 мин»."""
    value = _as_seconds(seconds)
    total_minutes = int(round(value / 60.0))
    if total_minutes <= 0:
        return "меньше минуты" if value > 0 else "0 мин"
    hours, minutes = divmod(total_minutes, 60)
    if hours and minutes:
        return f"{hours} ч {minutes} мин"
    if hours:
        return f"{hours} ч"
    return f"{minutes} мин"


def _clean_cmd(text: Any) -> str:
    raw = str(text or "").casefold().replace("ё", "е")
    raw = re.sub(r"[^a-zа-я0-9]+", " ", raw)
    raw = _POLITE_RE.sub(" ", raw)
    tokens = raw.split()
    while tokens and tokens[0] in _LEADING_FILLERS:
        tokens.pop(0)
    while tokens and tokens[-1] in _LEADING_FILLERS:
        tokens.pop()
    return " ".join(tokens)


# --------------------------------------------------------------------------- #
# состояние: атомарный JSON, RLock, терпимость к мусору
# --------------------------------------------------------------------------- #
def _default_state(day: str | None = None) -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "day": day or date.today().isoformat(),
        "active_seconds": 0.0,
        "active_today_seconds": 0.0,
        "last_tick_ts": 0.0,
        "last_reminder_ts": 0.0,
        "last_break_ts": 0.0,
        "reminders_today": 0,
        "reminders_by_day": {},
        "total_reminders": 0,
        "enabled": True,
        "interval_override_minutes": None,
    }


def _clean_day_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _normalize_state(data: Any, today_key: str | None = None) -> dict[str, Any]:
    """Собрать валидное состояние из чего угодно (dict/мусор/старая версия)."""
    fallback_day = today_key or date.today().isoformat()
    state = _default_state(fallback_day)
    if not isinstance(data, dict):
        return state
    day = _clean_day_key(data.get("day")) or fallback_day
    state["day"] = day
    state["active_seconds"] = _as_seconds(data.get("active_seconds"))
    active_today = _as_number(data.get("active_today_seconds"))
    state["active_today_seconds"] = (
        max(0.0, active_today) if active_today is not None else state["active_seconds"]
    )
    for key in ("last_tick_ts", "last_reminder_ts", "last_break_ts"):
        state[key] = _as_seconds(data.get(key))
    enabled = data.get("enabled", True)
    state["enabled"] = enabled if isinstance(enabled, bool) else True
    override = _as_number(data.get("interval_override_minutes"))
    if override is not None:
        override_int = int(round(override))
        state["interval_override_minutes"] = max(
            MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, override_int)
        )
    by_day: dict[str, int] = {}
    raw_by_day = data.get("reminders_by_day")
    if isinstance(raw_by_day, dict):
        for raw_key, raw_count in raw_by_day.items():
            key = _clean_day_key(raw_key)
            count = _as_number(raw_count)
            if key is None or count is None or count < 0:
                continue
            by_day[key] = int(round(count))
    reminders_today = _as_number(data.get("reminders_today"))
    if by_day:
        state["reminders_by_day"] = by_day
    elif reminders_today is not None and reminders_today > 0:
        state["reminders_by_day"] = {day: int(round(reminders_today))}
    # ≤7 самых свежих дат
    if len(state["reminders_by_day"]) > MAX_REMINDER_HISTORY_DAYS:
        newest = sorted(state["reminders_by_day"])[-MAX_REMINDER_HISTORY_DAYS:]
        state["reminders_by_day"] = {key: state["reminders_by_day"][key] for key in newest}
    state["reminders_today"] = int(state["reminders_by_day"].get(day, 0))
    total = _as_number(data.get("total_reminders"))
    state["total_reminders"] = (
        max(0, int(round(total))) if total is not None else sum(state["reminders_by_day"].values())
    )
    return state


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """mkstemp → write → flush → fsync → os.replace; временный файл убирается."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _read_state_file(path: Path) -> Any:
    """Сырое содержимое JSON или None; битый JSON/нет файла — не ошибка."""
    try:
        raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        log.debug("break_coach: битый JSON состояния — начинаю с чистого")
        return None


# --------------------------------------------------------------------------- #
# idle: только чтение GetLastInputInfo, без реального ввода
# --------------------------------------------------------------------------- #
try:  # на Windows; на других платформах структура не нужна
    from ctypes import wintypes as _wintypes

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", _wintypes.UINT), ("dwTime", _wintypes.DWORD)]
except Exception:  # pragma: no cover - не-Windows
    _LASTINPUTINFO = None  # type: ignore[assignment,misc]


def _get_last_input_idle_ms() -> int | None:
    """Миллисекунды с последнего ввода (Windows) или None при любой проблеме."""
    if sys.platform != "win32":
        return None
    try:
        if _LASTINPUTINFO is None:
            return None
        user32 = ctypes.windll.user32
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        now_tick = int(user32.GetTickCount())
        elapsed = (now_tick - int(info.dwTime)) & 0xFFFFFFFF
        return int(elapsed)
    except Exception as exc:  # noqa: BLE001 — idle не должна ронять ничего
        log.debug("break_coach: idle unavailable (%s)", type(exc).__name__)
        return None


def idle_seconds(now: Any = None) -> float | None:
    """Секунды бездействия пользователя в Windows или None.

    Чтение ``GetLastInputInfo``/``GetTickCount``; никакого ввода не делает.
    ``now`` оставлен для единообразия сигнатур и в реальном расчёте не
    используется (системный счётчик тиков не зависит от переданного момента).
    При ошибке, исключении или не-Windows — ``None``.
    """
    try:
        idle_ms = _get_last_input_idle_ms()
        if idle_ms is None:
            return None
        number = _as_number(idle_ms)
        if number is None:
            return None
        return max(0.0, number / 1000.0)
    except Exception as exc:  # noqa: BLE001
        log.debug("break_coach: idle_seconds failed (%s)", type(exc).__name__)
        return None


def _coerce_idle(value: Any) -> float | None:
    number = _as_number(value)
    if number is None or number < 0:
        return None
    return float(number)


# --------------------------------------------------------------------------- #
# текст напоминания
# --------------------------------------------------------------------------- #
def _is_quiet_hour(hour: int) -> bool:
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def _reminder_text(active_seconds: float, hour: int | None = None) -> str:
    if hour is not None and _is_quiet_hour(int(hour)):
        return REMINDER_TEXTS["night"]
    minutes = active_seconds / 60.0
    if minutes < 70.0:
        return REMINDER_TEXTS["short"]
    if minutes < 100.0:
        return REMINDER_TEXTS["long"]
    return REMINDER_TEXTS["very_long"]


def _format_report(state: dict[str, Any], cfg: Any) -> str:
    total = _as_seconds(state.get("active_today_seconds"))
    current = _as_seconds(state.get("active_seconds"))
    effective = bool(state.get("enabled", True)) and _cfg_bool(
        cfg, "break_reminders_enabled", True
    )
    status = "включены" if effective else "выключены"
    return (
        f"Сегодня за компьютером примерно {format_duration(total)}; "
        f"без паузы — {format_duration(current)}. Напоминания о паузе {status}."
    )


# --------------------------------------------------------------------------- #
# команды handle
# --------------------------------------------------------------------------- #
_STATUS_CMDS = frozenset(
    {
        "как долго я сижу",
        "как долго я сижу за компьютером",
        "как долго я уже сижу",
        "как долго я уже сижу за компьютером",
        "как долго я за компьютером",
        "как долго я уже за компьютером",
        "сколько я уже за компьютером",
        "сколько я уже сижу за компьютером",
        "сколько я сегодня за компьютером",
        "сколько я сегодня сижу за компьютером",
        "сколько времени я сегодня за компьютером",
        "сколько времени я за компьютером",
        "сколько времени я уже за компьютером",
        "сколько я за компьютером",
        "сколько времени я сегодня сижу за компьютером",
    }
)
_STATUS_RE = re.compile(r"^(?:сколько|как долго)\b.*\b(?:за компьютером|за компом)\b")

_BREAK_CMDS = frozenset(
    {
        "я встал",
        "я встала",
        "я размялся",
        "я размялась",
        "я сделал паузу",
        "я сделала паузу",
        "я сделал перерыв",
        "я сделала перерыв",
        "я вернулся",
        "я вернулась",
        "я сделал разминку",
        "я сделала разминку",
        "я сходил размяться",
        "я сходила размяться",
    }
)

_DISABLE_CMDS = frozenset(
    {
        "выключи напоминания о паузе",
        "выключи напоминания про паузу",
        "отключи напоминания о паузе",
        "отключи напоминания про паузу",
        "не напоминай про паузу",
        "не напоминай о паузе",
        "не напоминай мне про паузу",
        "не напоминай мне о паузе",
        "не надо напоминать про паузу",
        "не надо напоминать о паузе",
        "перестань напоминать о паузе",
        "перестань напоминать про паузу",
    }
)
_ENABLE_CMDS = frozenset(
    {
        "включи напоминания о паузе",
        "включи напоминания про паузу",
        "включи напоминания о паузах",
        "верни напоминания о паузе",
        "верни напоминания про паузу",
        "напоминай про паузу",
        "напоминай о паузе",
        "напоминай мне про паузу",
        "напоминай мне о паузе",
    }
)
_INTERVAL_RE = re.compile(
    r"^напоминай(?:\s+мне)?\s+(?:про|о)\s+пауз[аеуы]?\s+"
    r"(?:каждые|через)\s+(\d{1,4})\s*(?:минут[аы]?|мин)(?![а-я0-9])"
)


# --------------------------------------------------------------------------- #
# BreakCoach
# --------------------------------------------------------------------------- #
class BreakCoach:
    """Мягкие напоминания о паузе с внедряемыми часами и idle-функцией.

    ``state_path=None`` → текущее значение ``BREAK_STATE_PATH`` (удобно для
    monkeypatch в тестах). ``clock`` — вызываемый объект без аргументов,
    возвращающий секунды Unix-эпохи; ``None`` → ``time.time`` в момент
    вызова. ``idle_fn`` — вызываемый объект без аргументов (или число) с
    секундами бездействия; если не задан, используется :func:`idle_seconds`.
    """

    def __init__(
        self,
        state_path: PathLike = None,
        clock: Callable[[], float] | None = None,
        idle_fn: Callable[[], Any] | Any = None,
    ) -> None:
        self._explicit_path = Path(state_path) if state_path not in (None, "") else None
        self._clock = clock if callable(clock) else None
        self._idle_fn = idle_fn
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else Path(BREAK_STATE_PATH)

    # ---------------------------------------------------------------- state
    def _load_locked(self, today_key: str | None = None) -> dict[str, Any]:
        raw = _read_state_file(self.path)
        return _normalize_state(raw, today_key)

    def _save_locked(self, state: dict[str, Any]) -> None:
        try:
            _atomic_write_json(self.path, state)
        except Exception as exc:  # noqa: BLE001 — сбой диска не должен ронять цикл
            log.warning("break_coach: не удалось сохранить состояние (%s)", type(exc).__name__)

    def load(self) -> dict[str, Any]:
        """Копия нормализованного состояния (без побочных эффектов)."""
        with self._lock:
            state = self._load_locked()
            return dict(state)

    def _save_if_changed(self, state: dict[str, Any], original: dict[str, Any]) -> None:
        if state != original:
            self._save_locked(state)

    def _resolve_idle(self, idle_fn: Any, now: Any) -> float | None:
        """Секунды бездействия или None (недоступно/ошибка/мусор)."""
        source = idle_fn if idle_fn is not None else self._idle_fn
        try:
            if callable(source):
                value = source()
            elif source is not None:
                value = source
            else:
                value = idle_seconds(now)
        except Exception as exc:  # noqa: BLE001
            log.debug("break_coach: idle_fn failed (%s)", type(exc).__name__)
            return None
        return _coerce_idle(value)

    # ----------------------------------------------------------------- tick
    def tick(
        self,
        *,
        now: NowLike = None,
        idle_fn: Any = None,
        cfg: Any = None,
    ) -> dict[str, Any] | None:
        """Один шаг наблюдения; возвращает напоминание о паузе или None."""
        with self._lock:
            ts = _now_ts(now, self._clock)
            today_key = _day_key(ts)
            state = self._load_locked(today_key)
            original = dict(state)
            state["reminders_by_day"] = dict(state["reminders_by_day"])

            if _as_seconds(state.get("last_tick_ts")) <= 0:
                state["last_tick_ts"] = 0.0
            if state["day"] != today_key:
                state["day"] = today_key
                state["active_seconds"] = 0.0
                state["active_today_seconds"] = 0.0
                state["last_tick_ts"] = 0.0
                state["reminders_today"] = int(state["reminders_by_day"].get(today_key, 0))

            cfg_enabled = _cfg_bool(cfg, "break_reminders_enabled", True)
            if not cfg_enabled or not bool(state.get("enabled", True)):
                # Не напоминаем и не копим; сдвигаем отметку времени, чтобы
                # после включения не добавить старую большую дельту.
                state["last_tick_ts"] = ts
                self._save_if_changed(state, original)
                return None

            idle = self._resolve_idle(idle_fn, now)
            reset_after = _cfg_minutes(
                cfg, "break_idle_reset_seconds", DEFAULT_BREAK_IDLE_RESET_SECONDS, minimum=1.0
            )
            if idle is not None and idle >= reset_after:
                # Человек отошёл/отдохнул — не наказываем, начинаем цикл заново.
                state["active_seconds"] = 0.0
                state["last_tick_ts"] = ts
                state["last_break_ts"] = max(_as_seconds(state.get("last_break_ts")), ts)
                self._save_if_changed(state, original)
                return None

            previous_tick = _as_seconds(state.get("last_tick_ts"))
            if idle is None and previous_tick > 0 and (ts - previous_tick) > reset_after:
                # Fallback без idle: большой разрыв между тиками — это была пауза.
                state["active_seconds"] = 0.0
                state["last_tick_ts"] = ts
                state["last_break_ts"] = max(_as_seconds(state.get("last_break_ts")), ts)
                self._save_if_changed(state, original)
                return None
            delta = ts - previous_tick if previous_tick > 0 else 0.0
            if delta < 0:
                delta = 0.0
            if delta > MAX_TICK_DELTA_SECONDS:
                delta = MAX_TICK_DELTA_SECONDS
            state["active_seconds"] = _as_seconds(state.get("active_seconds")) + delta
            state["active_today_seconds"] = _as_seconds(state.get("active_today_seconds")) + delta
            state["last_tick_ts"] = ts

            after_minutes = _cfg_minutes(
                cfg, "break_after_minutes", DEFAULT_BREAK_AFTER_MINUTES, minimum=1.0
            )
            override = _as_number(state.get("interval_override_minutes"))
            if override is not None and override > 0:
                after_minutes = float(
                    max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, int(round(override))))
                )
            cooldown_minutes = _cfg_minutes(
                cfg, "break_cooldown_minutes", DEFAULT_BREAK_COOLDOWN_MINUTES, minimum=0.0
            )
            max_per_day_number = _as_number(
                _cfg_get(cfg, "break_max_per_day", DEFAULT_BREAK_MAX_PER_DAY)
            )
            max_per_day = (
                max(0, int(round(max_per_day_number)))
                if max_per_day_number is not None
                else DEFAULT_BREAK_MAX_PER_DAY
            )
            hour = datetime.fromtimestamp(ts).hour
            today_count = int(state["reminders_by_day"].get(today_key, 0))
            state["reminders_today"] = today_count
            last_reminder = _as_seconds(state.get("last_reminder_ts"))
            cooldown_ok = (ts - last_reminder) >= cooldown_minutes * 60.0

            if (
                state["active_seconds"] >= after_minutes * 60.0
                and cooldown_ok
                and today_count < max_per_day
            ):
                text = _reminder_text(state["active_seconds"], hour)
                active_minutes = max(1, int(round(state["active_seconds"] / 60.0)))
                state["active_seconds"] = 0.0
                state["last_reminder_ts"] = ts
                today_count += 1
                state["reminders_by_day"][today_key] = today_count
                state["reminders_today"] = today_count
                state["total_reminders"] = int(_as_seconds(state.get("total_reminders"))) + 1
                if len(state["reminders_by_day"]) > MAX_REMINDER_HISTORY_DAYS:
                    newest = sorted(state["reminders_by_day"])[-MAX_REMINDER_HISTORY_DAYS:]
                    state["reminders_by_day"] = {
                        key: state["reminders_by_day"][key] for key in newest
                    }
                self._save_locked(state)
                return {
                    "kind": "break",
                    "text": text,
                    "active_minutes": active_minutes,
                    "idle_seconds": float(idle) if idle is not None else None,
                }

            self._save_if_changed(state, original)
            return None

    # --------------------------------------------------------------- handle
    def handle(
        self,
        text: str,
        *,
        now: NowLike = None,
        cfg: Any = None,
        idle_fn: Any = None,
    ) -> str | None:
        """Локальная команда про паузу; None — фраза не наша.

        ``idle_fn`` принимается для единообразия с ``tick`` и здесь не нужен:
        команды не зависят от бездействия. Исключения наружу не выходят.
        """
        try:
            if not isinstance(text, str) or not text.strip():
                return None
            cmd = _clean_cmd(text)
            if not cmd:
                return None
            with self._lock:
                ts = _now_ts(now, self._clock)
                today_key = _day_key(ts)
                state = self._load_locked(today_key)
                original = dict(state)
                state["reminders_by_day"] = dict(state["reminders_by_day"])
                if state["day"] != today_key:
                    state["day"] = today_key
                    state["active_seconds"] = 0.0
                    state["active_today_seconds"] = 0.0
                    state["last_tick_ts"] = 0.0
                    state["reminders_today"] = int(state["reminders_by_day"].get(today_key, 0))

                # --- статус
                if cmd in _STATUS_CMDS or _STATUS_RE.match(cmd):
                    if (
                        _as_seconds(state.get("last_tick_ts")) <= 0
                        and _as_seconds(state.get("active_seconds")) <= 0
                        and _as_seconds(state.get("active_today_seconds")) <= 0
                    ):
                        self._save_if_changed(state, original)
                        return NO_DATA_REPLY
                    reply = _format_report(state, cfg)
                    self._save_if_changed(state, original)
                    return reply

                # --- override интервала
                match = _INTERVAL_RE.match(cmd)
                if match is not None:
                    minutes = int(match.group(1))
                    minutes = max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, minutes))
                    state["interval_override_minutes"] = minutes
                    self._save_locked(state)
                    word = _plural_ru(minutes, "минуту", "минуты", "минут")
                    return f"Хорошо, буду напоминать о паузе каждые {minutes} {word}."

                # --- пауза засчитана
                if cmd in _BREAK_CMDS:
                    state["active_seconds"] = 0.0
                    state["last_break_ts"] = ts
                    state["last_tick_ts"] = ts
                    self._save_locked(state)
                    return BREAK_ACK_REPLY

                # --- включить/выключить
                if cmd in _DISABLE_CMDS:
                    state["enabled"] = False
                    self._save_locked(state)
                    return DISABLED_REPLY
                if cmd in _ENABLE_CMDS:
                    state["enabled"] = True
                    self._save_locked(state)
                    return ENABLED_REPLY

                self._save_if_changed(state, original)
                return None
        except Exception as exc:  # noqa: BLE001 — handle никогда не бросает
            log.warning("break_coach: сбой обработки (%s)", type(exc).__name__)
            return None


# --------------------------------------------------------------------------- #
# модульные функции (общий экземпляр с общим RLock)
# --------------------------------------------------------------------------- #
_DEFAULT_COACH = BreakCoach()


def tick(
    *,
    now: NowLike = None,
    idle_fn: Any = None,
    cfg: Any = None,
) -> dict[str, Any] | None:
    """Шаг наблюдения для Pipeline: ``tick(now=..., cfg=cfg)``."""
    return _DEFAULT_COACH.tick(now=now, idle_fn=idle_fn, cfg=cfg)


def handle(
    text: str,
    *,
    now: NowLike = None,
    cfg: Any = None,
    idle_fn: Any = None,
) -> str | None:
    """Обработать команду про паузу; ``None`` — фраза не наша."""
    return _DEFAULT_COACH.handle(text, now=now, cfg=cfg, idle_fn=idle_fn)


__all__ = [
    "BREAK_STATE_PATH",
    "BreakCoach",
    "DEFAULT_BREAK_AFTER_MINUTES",
    "DEFAULT_BREAK_COOLDOWN_MINUTES",
    "DEFAULT_BREAK_IDLE_RESET_SECONDS",
    "DEFAULT_BREAK_MAX_PER_DAY",
    "MAX_TICK_DELTA_SECONDS",
    "MAX_REMINDER_HISTORY_DAYS",
    "MIN_INTERVAL_MINUTES",
    "MAX_INTERVAL_MINUTES",
    "REMINDER_TEXTS",
    "BREAK_ACK_REPLY",
    "NO_DATA_REPLY",
    "DISABLED_REPLY",
    "ENABLED_REPLY",
    "format_duration",
    "idle_seconds",
    "tick",
    "handle",
]
